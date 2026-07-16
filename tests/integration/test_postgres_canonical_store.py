from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

import pytest

from company_resolver.adapters.postgres.canonical_store import PostgresCanonicalStore
from company_resolver.domain.errors import (
    ApprovalConflict,
    ExpectedVersionConflict,
    IdempotencyConflict,
    InvariantViolation,
)
from company_resolver.domain.model import (
    CompanyIdentifier,
    CompanyProfile,
    DecisionKind,
    EvidenceKind,
    Idempotency,
    IdentifierVerification,
    IdentityEvidence,
    ResolutionPlan,
    SourceRecord,
    StewardshipApproval,
    StewardshipOperationRequest,
)

pytestmark = pytest.mark.integration


def source_record(*, native_key: str) -> SourceRecord:
    now = datetime.now(UTC)
    return SourceRecord(
        source_record_id=uuid4(),
        source_system="registry",
        source_native_key=native_key,
        source_version="1",
        schema_version="registry-v1",
        extraction_version="extract-v1",
        payload_hash=sha256(native_key.encode()).digest(),
        raw_object_uri=f"s3://company-raw/UK/{native_key}.json",
        raw_object_etag=None,
        source_event_time=now,
        ingested_at=now,
        data_owner="registry-team",
        residency_partition="UK",
        security_classification="INTERNAL",
    )


def idempotency(key: str, request: str, actor: str = "resolver-worker") -> Idempotency:
    return Idempotency(key=key, request_hash=sha256(request.encode()).digest(), actor_id=actor)


def exact_evidence() -> IdentityEvidence:
    return IdentityEvidence(
        kind=EvidenceKind.AUTHORITATIVE_IDENTIFIER,
        feature_name="registration_identifier",
        comparison="exact",
        explanation="Verified registration identifier agrees",
        ruleset_version="rules-v1",
    )


def profile(*, name: str, registration_id: str | None = None) -> CompanyProfile:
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
    return CompanyProfile(
        preferred_legal_name=name,
        jurisdiction_code="GB",
        legal_form_code="PLC",
        lifecycle_status="active",
        survivorship_ruleset_version="survivorship-v1",
        residency_partition="UK",
        security_classification="INTERNAL",
        identifiers=identifiers,
    )


def create_plan(record_id: UUID, company_profile: CompanyProfile) -> ResolutionPlan:
    return ResolutionPlan(
        source_record_id=record_id,
        decision=DecisionKind.CREATE,
        candidate_company_id=None,
        expected_company_version=None,
        profile=company_profile,
        evidence=(),
        reason_code="NO_EXISTING_ENTITY",
        ruleset_version="rules-v1",
        normalization_version="normalization-v1",
        decided_at=datetime.now(UTC),
    )


def assign_plan(record_id: UUID, company_id: UUID, expected_version: int) -> ResolutionPlan:
    return ResolutionPlan(
        source_record_id=record_id,
        decision=DecisionKind.ASSIGN,
        candidate_company_id=company_id,
        expected_company_version=expected_version,
        profile=None,
        evidence=(exact_evidence(),),
        reason_code="EXACT_REGISTRATION_ID",
        ruleset_version="rules-v1",
        normalization_version="normalization-v1",
        decided_at=datetime.now(UTC),
    )


def record(store: PostgresCanonicalStore, item: SourceRecord) -> None:
    stored = store.record_source(item, idempotency(f"source-{item.source_record_id}", str(item)))
    assert stored == item


def test_verified_authoritative_identifier_is_unique_across_companies(database_url: str) -> None:
    store = PostgresCanonicalStore(database_url)
    first = source_record(native_key="first")
    second = source_record(native_key="second")
    record(store, first)
    record(store, second)

    store.commit(
        create_plan(
            first.source_record_id,
            profile(name="Acme One plc", registration_id="01234567"),
        ),
        idempotency("create-first", "create-first"),
    )
    events_before = store.unpublished_events(limit=100)

    with pytest.raises(InvariantViolation, match="authoritative identifier"):
        store.commit(
            create_plan(
                second.source_record_id,
                profile(name="Acme Two plc", registration_id="01234567"),
            ),
            idempotency("create-second", "create-second"),
        )

    assert store.unpublished_events(limit=100) == events_before


def test_source_record_cannot_have_overlapping_active_assignments(database_url: str) -> None:
    store = PostgresCanonicalStore(database_url)
    first = source_record(native_key="source-a")
    second = source_record(native_key="source-b")
    record(store, first)
    record(store, second)
    first_company = store.commit(
        create_plan(first.source_record_id, profile(name="First plc")),
        idempotency("first-company", "first-company"),
    ).company
    second_company = store.commit(
        create_plan(second.source_record_id, profile(name="Second plc")),
        idempotency("second-company", "second-company"),
    ).company

    with pytest.raises(InvariantViolation, match="overlapping active assignment"):
        store.commit(
            assign_plan(first.source_record_id, second_company.company_id, 1),
            idempotency("overlap", "overlap"),
        )

    assert store.snapshot(first_company.company_id).assigned_source_record_ids == (
        first.source_record_id,
    )


def test_stale_expected_version_rejects_assignment(database_url: str) -> None:
    store = PostgresCanonicalStore(database_url)
    first = source_record(native_key="version-a")
    second = source_record(native_key="version-b")
    third = source_record(native_key="version-c")
    for item in (first, second, third):
        record(store, item)

    company = store.commit(
        create_plan(first.source_record_id, profile(name="Versioned plc")),
        idempotency("create-versioned", "create-versioned"),
    ).company
    updated = store.commit(
        assign_plan(second.source_record_id, company.company_id, expected_version=1),
        idempotency("assign-second", "assign-second"),
    ).company

    with pytest.raises(ExpectedVersionConflict, match="expected version 1"):
        store.commit(
            assign_plan(third.source_record_id, company.company_id, expected_version=1),
            idempotency("assign-third", "assign-third"),
        )

    assert updated.entity_version == 2
    assert store.snapshot(company.company_id).assigned_source_record_ids == tuple(
        sorted((first.source_record_id, second.source_record_id), key=str)
    )


def test_commit_idempotency_replays_same_result_and_rejects_changed_request(
    database_url: str,
) -> None:
    store = PostgresCanonicalStore(database_url)
    item = source_record(native_key="idempotent")
    record(store, item)
    plan = create_plan(item.source_record_id, profile(name="Idempotent plc"))
    key = idempotency("create-idempotent", "same-request")

    first = store.commit(plan, key)
    replay = store.commit(plan, key)

    assert replay.replayed is True
    assert replay.company == first.company
    assert replay.decision_id == first.decision_id
    assert replay.outbox_event_id == first.outbox_event_id

    with pytest.raises(IdempotencyConflict, match="different request"):
        store.commit(plan, idempotency("create-idempotent", "changed-request"))


def test_dual_control_operation_cannot_be_approved_by_requester(database_url: str) -> None:
    store = PostgresCanonicalStore(database_url)
    now = datetime.now(UTC)
    operation_id = uuid4()
    store.request_operation(
        StewardshipOperationRequest(
            operation_id=operation_id,
            operation_type="merge",
            requester_actor_id="steward-a",
            dual_control_required=True,
            idempotency_key="merge-request-1",
            request_hash=sha256(b"merge-request").digest(),
            reason_code="DUPLICATE_ENTITY",
            justification="Verified duplicate legal entity",
            preview_hash=sha256(b"preview").digest(),
            preview_expires_at=now + timedelta(minutes=30),
            requested_at=now,
        )
    )

    with pytest.raises(ApprovalConflict, match="requester"):
        store.approve_operation(
            StewardshipApproval(
                operation_id=operation_id,
                approver_actor_id="steward-a",
                decision="approve",
                reason="Looks correct",
                decided_at=now,
            )
        )


def test_company_change_and_outbox_event_are_observed_atomically(database_url: str) -> None:
    store = PostgresCanonicalStore(database_url)
    first = source_record(native_key="atomic-a")
    second = source_record(native_key="atomic-b")
    record(store, first)
    record(store, second)
    committed = store.commit(
        create_plan(first.source_record_id, profile(name="Atomic plc")),
        idempotency("atomic-create", "atomic-create"),
    )

    matching_events = tuple(
        event
        for event in store.unpublished_events(limit=100)
        if event.aggregate_id == committed.company.company_id
    )
    assert len(matching_events) == 1
    assert matching_events[0].event_id == committed.outbox_event_id
    assert matching_events[0].aggregate_version == committed.company.entity_version
    assert store.snapshot(committed.company.company_id) == committed.company

    event_count = len(store.unpublished_events(limit=100))
    with pytest.raises(ExpectedVersionConflict):
        store.commit(
            assign_plan(second.source_record_id, committed.company.company_id, expected_version=99),
            idempotency("atomic-stale", "atomic-stale"),
        )
    assert len(store.unpublished_events(limit=100)) == event_count
