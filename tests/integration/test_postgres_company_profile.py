from datetime import UTC, datetime
from uuid import uuid4

import pytest

from company_resolver.adapters.postgres.canonical_store import PostgresCanonicalStore
from company_resolver.adapters.postgres.company_profile import PostgresCompanyProfileReader
from company_resolver.domain.model import (
    CompanyProfile,
    DecisionKind,
    Idempotency,
    ResolutionPlan,
    SourceRecord,
)
from company_resolver.modules.authorization import (
    AuthorizedScope,
    Classification,
    Purpose,
)

pytestmark = pytest.mark.integration


def _scope(residency: str) -> AuthorizedScope:
    return AuthorizedScope(
        actor_id="analyst-1",
        purpose=Purpose(code="CUSTOMER_SERVICE", case_id=None),
        residency_partitions=frozenset({residency}),
        classification_ceiling=Classification.INTERNAL,
        allowed_source_systems=frozenset({"registry"}),
        allowed_search_fields=frozenset(),
        allowed_related_record_types=frozenset(),
        max_results=20,
        max_relationship_page_size=25,
        dual_control_required=False,
        scope_id=f"scope-{residency}",
    )


def test_reads_authorized_profile_sources_and_decisions_without_cross_residency_leakage(
    database_url: str,
) -> None:
    now = datetime.now(UTC)
    source_id = uuid4()
    store = PostgresCanonicalStore(database_url)
    store.record_source(
        SourceRecord(
            source_record_id=source_id,
            source_system="registry",
            source_native_key="GB-01234567",
            source_version="1",
            schema_version="registry-v1",
            extraction_version="extract-v1",
            payload_hash=b"payload",
            raw_object_uri="s3://company-raw/uk/source.json",
            raw_object_etag=None,
            source_event_time=now,
            ingested_at=now,
            data_owner="registry-team",
            residency_partition="UK",
            security_classification="INTERNAL",
        ),
        Idempotency(key="record-source", request_hash=b"source", actor_id="ingestion"),
    )
    committed = store.commit(
        ResolutionPlan(
            source_record_id=source_id,
            decision=DecisionKind.CREATE,
            candidate_company_id=None,
            expected_company_version=None,
            profile=CompanyProfile(
                preferred_legal_name="ACME Bank plc",
                jurisdiction_code="GB",
                legal_form_code="PLC",
                lifecycle_status="active",
                survivorship_ruleset_version="survivorship-v1",
                residency_partition="UK",
                security_classification="INTERNAL",
            ),
            evidence=(),
            reason_code="NEW_LEGAL_ENTITY",
            ruleset_version="rules-v1",
            normalization_version="normalization-v1",
            decided_at=now,
        ),
        Idempotency(key="create-company", request_hash=b"commit", actor_id="resolver"),
    )

    reader = PostgresCompanyProfileReader(database_url)
    detail = reader.get(committed.company.company_id, _scope("UK"))

    assert detail is not None
    assert detail.preferred_legal_name == "ACME Bank plc"
    assert detail.entity_version == 1
    assert len(reader.source_records(committed.company.company_id, _scope("UK"))) == 1
    assert len(reader.decision_history(committed.company.company_id, _scope("UK"))) == 1
    assert reader.get(committed.company.company_id, _scope("EU")) is None
    assert reader.source_records(committed.company.company_id, _scope("EU")) == ()
    assert reader.decision_history(committed.company.company_id, _scope("EU")) == ()
