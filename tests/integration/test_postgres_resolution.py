from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

import pytest

from company_resolver.adapters.postgres.canonical_store import PostgresCanonicalStore
from company_resolver.adapters.postgres.normalized_attribute_store import (
    PostgresNormalizedAttributeStore,
)
from company_resolver.adapters.postgres.resolution import (
    PostgresResolutionRepository,
    PostgresReviewStore,
)
from company_resolver.domain.model import (
    CompanyIdentifier,
    CompanyProfile,
    CompanySnapshot,
    DecisionKind,
    Idempotency,
    IdentifierVerification,
    ResolutionPlan,
    SourceRecord,
)
from company_resolver.modules.normalization.model import (
    NormalizationContext,
    NormalizationInput,
)
from company_resolver.modules.normalization.service import NormalizationModule
from company_resolver.modules.resolution.model import ResolutionRunContext
from company_resolver.modules.resolution.service import ResolutionModule

pytestmark = pytest.mark.integration


def source_record(native_key: str) -> SourceRecord:
    now = datetime.now(UTC)
    return SourceRecord(
        source_record_id=uuid4(),
        source_system="resolution-test",
        source_native_key=native_key,
        source_version="1",
        schema_version="v1",
        extraction_version="v1",
        payload_hash=sha256(native_key.encode()).digest(),
        raw_object_uri=f"s3://test/{native_key}.json",
        raw_object_etag="etag",
        source_event_time=now,
        ingested_at=now,
        data_owner="test",
        residency_partition="UK",
        security_classification="INTERNAL",
    )


def idem(key: str) -> Idempotency:
    return Idempotency(
        key=key,
        request_hash=sha256(key.encode()).digest(),
        actor_id="resolution-test",
    )


def create_company(
    store: PostgresCanonicalStore,
    record: SourceRecord,
    *,
    name: str,
    registration_id: str | None,
) -> CompanySnapshot:
    identifiers = ()
    if registration_id is not None:
        identifiers = (
            CompanyIdentifier(
                identifier_type="registration_number",
                authority="companies_house",
                jurisdiction_code="GB",
                raw_value=registration_id,
                normalized_value=registration_id,
                verification_status=IdentifierVerification.VERIFIED,
                is_authoritative=True,
            ),
        )
    plan = ResolutionPlan(
        source_record_id=record.source_record_id,
        decision=DecisionKind.CREATE,
        candidate_company_id=None,
        expected_company_version=None,
        profile=CompanyProfile(
            preferred_legal_name=name,
            jurisdiction_code="GB",
            legal_form_code="PLC",
            lifecycle_status="active",
            survivorship_ruleset_version="survivorship-v1",
            residency_partition="UK",
            security_classification="INTERNAL",
            identifiers=identifiers,
        ),
        evidence=(),
        reason_code="TEST_CREATE",
        ruleset_version="ruleset-v1",
        normalization_version="normalization-v1",
        decided_at=datetime.now(UTC),
    )
    return store.commit(plan, idem(f"create-{record.source_record_id}")).company


def normalize_source(
    database_url: str,
    store: PostgresCanonicalStore,
    record: SourceRecord,
    payload: dict[str, object],
) -> None:
    store.record_source(record, idem(f"record-{record.source_record_id}"))
    normalized = NormalizationModule.from_config_directory("config/normalization").normalize(
        NormalizationInput(
            source_record_id=record.source_record_id,
            payload=payload,
            observed_at=datetime.now(UTC),
        ),
        NormalizationContext(jurisdiction_code="GB", default_phone_region="GB"),
    )
    PostgresNormalizedAttributeStore(database_url).persist(normalized)


def run_context() -> ResolutionRunContext:
    return ResolutionRunContext(
        run_id=uuid4(),
        jurisdiction_code="GB",
        residency_partition="UK",
        security_classification="INTERNAL",
        decided_at=datetime.now(UTC),
    )


def test_exact_identifier_resolution_commits_assignment(database_url: str) -> None:
    canonical_store = PostgresCanonicalStore(database_url)
    canonical_source = source_record("canonical")
    canonical_store.record_source(canonical_source, idem("record-canonical"))
    company = create_company(
        canonical_store,
        canonical_source,
        name="Acme Bank plc",
        registration_id="01234567",
    )
    incoming = source_record("incoming-exact")
    normalize_source(
        database_url,
        canonical_store,
        incoming,
        {
            "legal_name": "ACME BANK PUBLIC LIMITED COMPANY",
            "jurisdiction_code": "GB",
            "identifiers": [
                {
                    "type": "registration_number",
                    "authority": "companies_house",
                    "jurisdiction": "GB",
                    "value": "01234567",
                    "verified": True,
                }
            ],
        },
    )
    repository = PostgresResolutionRepository(database_url)
    outcome = ResolutionModule.from_config_directory(
        "config/resolution",
        attributes=PostgresNormalizedAttributeStore(database_url),
        candidates=repository,
        constraints=repository,
    ).resolve(incoming.source_record_id, run_context())

    assert outcome.plan.decision is DecisionKind.ASSIGN
    committed = canonical_store.commit(outcome.plan, idem("commit-exact-resolution"))
    assert committed.company.entity_version == company.entity_version + 1
    assert incoming.source_record_id in committed.company.assigned_source_record_ids


def test_fuzzy_only_resolution_creates_persisted_review(database_url: str) -> None:
    canonical_store = PostgresCanonicalStore(database_url)
    canonical_source = source_record("review-canonical")
    canonical_store.record_source(canonical_source, idem("record-review-canonical"))
    company = create_company(
        canonical_store,
        canonical_source,
        name="Acme Bank plc",
        registration_id=None,
    )
    incoming = source_record("incoming-review")
    normalize_source(
        database_url,
        canonical_store,
        incoming,
        {"legal_name": "Acme Bank plc", "jurisdiction_code": "GB"},
    )
    repository = PostgresResolutionRepository(database_url)
    review_store = PostgresReviewStore(database_url)
    outcome = ResolutionModule.from_config_directory(
        "config/resolution",
        attributes=PostgresNormalizedAttributeStore(database_url),
        candidates=repository,
        constraints=repository,
        reviews=review_store,
    ).resolve(incoming.source_record_id, run_context())

    reviews = review_store.open_for_source(incoming.source_record_id)
    assert outcome.plan.decision is DecisionKind.REVIEW
    assert len(reviews) == 1
    assert reviews[0].candidate_company_ids == (company.company_id,)
    assert reviews[0].reason_code == "AMBIGUOUS_IDENTITY_REVIEW"
