from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

import psycopg
import pytest

from company_resolver.adapters.postgres.canonical_store import PostgresCanonicalStore
from company_resolver.adapters.postgres.stewardship import PostgresStewardshipRepository
from company_resolver.domain.errors import (
    ApprovalConflict,
    ExpectedVersionConflict,
    IdempotencyConflict,
)
from company_resolver.domain.model import (
    CompanyProfile,
    DecisionKind,
    EvidenceKind,
    Idempotency,
    IdentityEvidence,
    ResolutionPlan,
    SourceRecord,
)
from company_resolver.modules.stewardship import (
    ApplyOperation,
    ApprovalDecision,
    ApproveOperation,
    ContradictionConflict,
    InvalidPreviewToken,
    MergeOperation,
    PinOperation,
    PreviewConflict,
    PreviewExpired,
    PreviewOperation,
    RequestOperation,
    ReverseOperation,
    SplitOperation,
    StewardshipModule,
    UnpinOperation,
)

pytestmark = pytest.mark.integration

TOKEN_KEY = b"stewardship-integration-test-key"


def source_record(native_key: str) -> SourceRecord:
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


def profile(name: str) -> CompanyProfile:
    return CompanyProfile(
        preferred_legal_name=name,
        jurisdiction_code="GB",
        legal_form_code="PLC",
        lifecycle_status="active",
        survivorship_ruleset_version="survivorship-v1",
        residency_partition="UK",
        security_classification="INTERNAL",
    )


def create_company(store: PostgresCanonicalStore, native_key: str, name: str) -> tuple[UUID, UUID]:
    record = source_record(native_key)
    store.record_source(
        record,
        Idempotency(
            key=f"record-{native_key}",
            request_hash=sha256(f"record-{native_key}".encode()).digest(),
            actor_id="test",
        ),
    )
    result = store.commit(
        ResolutionPlan(
            source_record_id=record.source_record_id,
            decision=DecisionKind.CREATE,
            candidate_company_id=None,
            expected_company_version=None,
            profile=profile(name),
            evidence=(),
            reason_code="NO_EXISTING_ENTITY",
            ruleset_version="rules-v1",
            normalization_version="normalization-v1",
            decided_at=datetime.now(UTC),
        ),
        Idempotency(
            key=f"create-{native_key}",
            request_hash=sha256(f"create-{native_key}".encode()).digest(),
            actor_id="test",
        ),
    )
    return result.company.company_id, record.source_record_id


def assign_source(
    store: PostgresCanonicalStore, company_id: UUID, expected_version: int, native_key: str
) -> UUID:
    record = source_record(native_key)
    store.record_source(
        record,
        Idempotency(
            key=f"record-{native_key}",
            request_hash=sha256(f"record-{native_key}".encode()).digest(),
            actor_id="test",
        ),
    )
    store.commit(
        ResolutionPlan(
            source_record_id=record.source_record_id,
            decision=DecisionKind.ASSIGN,
            candidate_company_id=company_id,
            expected_company_version=expected_version,
            profile=None,
            evidence=(
                IdentityEvidence(
                    kind=EvidenceKind.AUTHORITATIVE_IDENTIFIER,
                    feature_name="registration_identifier",
                    comparison="exact",
                    explanation="Verified registration identifier agrees",
                    ruleset_version="rules-v1",
                ),
            ),
            reason_code="EXACT_REGISTRATION_ID",
            ruleset_version="rules-v1",
            normalization_version="normalization-v1",
            decided_at=datetime.now(UTC),
        ),
        Idempotency(
            key=f"assign-{native_key}",
            request_hash=sha256(f"assign-{native_key}".encode()).digest(),
            actor_id="test",
        ),
    )
    return record.source_record_id


def module(database_url: str) -> StewardshipModule:
    return StewardshipModule(
        PostgresStewardshipRepository(database_url),
        preview_token_key=TOKEN_KEY,
    )


def test_merge_preview_request_approve_apply_is_versioned_idempotent_and_dual_controlled(
    database_url: str,
) -> None:
    canonical = PostgresCanonicalStore(database_url)
    survivor_id, survivor_source_id = create_company(canonical, "merge-survivor", "Acme plc")
    retired_id, retired_source_id = create_company(canonical, "merge-retired", "ACME Limited")
    stewardship = module(database_url)
    now = datetime.now(UTC)

    preview = stewardship.preview(
        PreviewOperation(
            actor_id="steward-requester",
            operation=MergeOperation(
                survivor_company_id=survivor_id,
                merged_company_ids=(retired_id,),
            ),
            reason_code="DUPLICATE_ENTITY",
            justification="Registry evidence proves both records describe one legal entity.",
            dual_control_required=True,
            expires_at=now + timedelta(minutes=30),
        )
    )

    assert preview.expected_versions == ((survivor_id, 1), (retired_id, 1))
    assert preview.affected_source_record_ids == (retired_source_id,)
    assert preview.contradictions == ()

    requested = stewardship.request(
        RequestOperation(
            actor_id="steward-requester",
            preview_token=preview.preview_token,
            idempotency_key="merge-acme",
            requested_at=now,
        )
    )
    replay = stewardship.request(
        RequestOperation(
            actor_id="steward-requester",
            preview_token=preview.preview_token,
            idempotency_key="merge-acme",
            requested_at=now,
        )
    )
    assert replay == requested

    other_preview = stewardship.preview(
        PreviewOperation(
            actor_id="steward-requester",
            operation=MergeOperation(
                survivor_company_id=retired_id,
                merged_company_ids=(survivor_id,),
            ),
            reason_code="DUPLICATE_ENTITY",
            justification="A different requested merge.",
            dual_control_required=True,
            expires_at=now + timedelta(minutes=30),
        )
    )
    with pytest.raises(IdempotencyConflict, match="different request"):
        stewardship.request(
            RequestOperation(
                actor_id="steward-requester",
                preview_token=other_preview.preview_token,
                idempotency_key="merge-acme",
                requested_at=now,
            )
        )

    with pytest.raises(ApprovalConflict, match="requester"):
        stewardship.approve(
            ApproveOperation(
                operation_id=requested.operation_id,
                actor_id="steward-requester",
                decision=ApprovalDecision.APPROVE,
                reason="Self approval must fail.",
                decided_at=now + timedelta(seconds=1),
            )
        )

    approved = stewardship.approve(
        ApproveOperation(
            operation_id=requested.operation_id,
            actor_id="steward-approver",
            decision=ApprovalDecision.APPROVE,
            reason="Evidence and impact reviewed.",
            decided_at=datetime.now(UTC),
        )
    )
    assert approved.status.value == "approved"

    applied_at = datetime.now(UTC)
    applied = stewardship.apply(
        ApplyOperation(
            operation_id=requested.operation_id,
            actor_id="steward-approver",
            applied_at=applied_at,
        )
    )
    applied_replay = stewardship.apply(
        ApplyOperation(
            operation_id=requested.operation_id,
            actor_id="steward-approver",
            applied_at=datetime.now(UTC),
        )
    )

    assert applied.status.value == "applied"
    assert applied_replay.replayed is True
    assert applied_replay.affected_company_ids == applied.affected_company_ids
    survivor = canonical.snapshot(survivor_id)
    retired = canonical.snapshot(retired_id)
    assert survivor.entity_version == 2
    assert survivor.assigned_source_record_ids == tuple(
        sorted((survivor_source_id, retired_source_id), key=str)
    )
    assert retired.entity_version == 2
    assert retired.retired_at == applied_at
    assert retired.merged_into_company_id == survivor_id
    assert retired.assigned_source_record_ids == ()

    with psycopg.connect(database_url) as connection:
        event_rows = connection.execute(
            "SELECT aggregate_id, aggregate_version, event_type FROM outbox_event "
            "WHERE payload ->> 'operation_id' = %s ORDER BY aggregate_id",
            (str(requested.operation_id),),
        ).fetchall()
    assert {(row[0], row[1], row[2]) for row in event_rows} == {
        (survivor_id, 2, "canonical.companies.merged.v1"),
        (retired_id, 2, "canonical.company.redirected.v1"),
    }


def test_split_and_reversal_move_only_previewed_assignments(database_url: str) -> None:
    canonical = PostgresCanonicalStore(database_url)
    source_company_id, first_source_id = create_company(
        canonical, "split-first", "Combined Holdings plc"
    )
    moved_source_id = assign_source(canonical, source_company_id, 1, "split-moved")
    stewardship = module(database_url)
    now = datetime.now(UTC)

    preview = stewardship.preview(
        PreviewOperation(
            actor_id="split-requester",
            operation=SplitOperation(
                source_company_id=source_company_id,
                source_record_ids=(moved_source_id,),
                new_company_profile=profile("Separated Trading Limited"),
            ),
            reason_code="FALSE_MERGE",
            justification="The selected source belongs to a distinct legal entity.",
            dual_control_required=True,
            expires_at=now + timedelta(minutes=30),
        )
    )
    assert preview.expected_versions == ((source_company_id, 2),)
    assert preview.affected_source_record_ids == (moved_source_id,)

    requested = stewardship.request(
        RequestOperation(
            actor_id="split-requester",
            preview_token=preview.preview_token,
            idempotency_key="split-combined",
            requested_at=now,
        )
    )
    stewardship.approve(
        ApproveOperation(
            operation_id=requested.operation_id,
            actor_id="split-approver",
            decision=ApprovalDecision.APPROVE,
            reason="Split evidence reviewed.",
            decided_at=datetime.now(UTC),
        )
    )
    split_result = stewardship.apply(
        ApplyOperation(
            operation_id=requested.operation_id,
            actor_id="split-approver",
            applied_at=datetime.now(UTC),
        )
    )
    new_company_id = next(
        item for item in split_result.affected_company_ids if item != source_company_id
    )
    assert canonical.snapshot(source_company_id).assigned_source_record_ids == (first_source_id,)
    new_company = canonical.snapshot(new_company_id)
    assert new_company.entity_version == 1
    assert new_company.profile.preferred_legal_name == "Separated Trading Limited"
    assert new_company.assigned_source_record_ids == (moved_source_id,)

    reverse_preview = stewardship.preview(
        PreviewOperation(
            actor_id="reverse-requester",
            operation=ReverseOperation(original_operation_id=requested.operation_id),
            reason_code="RESTORE_OPERATION",
            justification="Reversal was independently reviewed and is required.",
            dual_control_required=True,
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    reverse_request = stewardship.request(
        RequestOperation(
            actor_id="reverse-requester",
            preview_token=reverse_preview.preview_token,
            idempotency_key="reverse-split-combined",
            requested_at=datetime.now(UTC),
        )
    )
    stewardship.approve(
        ApproveOperation(
            operation_id=reverse_request.operation_id,
            actor_id="reverse-approver",
            decision=ApprovalDecision.APPROVE,
            reason="Reversal impact reviewed.",
            decided_at=datetime.now(UTC),
        )
    )
    stewardship.apply(
        ApplyOperation(
            operation_id=reverse_request.operation_id,
            actor_id="reverse-approver",
            applied_at=datetime.now(UTC),
        )
    )

    restored = canonical.snapshot(source_company_id)
    retired_split = canonical.snapshot(new_company_id)
    assert restored.assigned_source_record_ids == tuple(
        sorted((first_source_id, moved_source_id), key=str)
    )
    assert restored.entity_version == 4
    assert retired_split.entity_version == 2
    assert retired_split.merged_into_company_id == source_company_id
    with psycopg.connect(database_url) as connection:
        original_status = connection.execute(
            "SELECT status FROM entity_operation WHERE operation_id = %s",
            (requested.operation_id,),
        ).fetchone()
    assert original_status == ("reversed",)


def test_pin_unpin_and_reversal_are_versioned_constraints(database_url: str) -> None:
    canonical = PostgresCanonicalStore(database_url)
    company_id, source_id = create_company(canonical, "pin-source", "Pinned Company plc")
    stewardship = module(database_url)

    pin_preview = stewardship.preview(
        PreviewOperation(
            actor_id="pin-steward",
            operation=PinOperation(source_record_id=source_id, company_id=company_id),
            reason_code="MANUAL_IDENTITY_CONFIRMATION",
            justification="The authoritative registry record was manually confirmed.",
            dual_control_required=False,
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    pin_request = stewardship.request(
        RequestOperation(
            actor_id="pin-steward",
            preview_token=pin_preview.preview_token,
            idempotency_key="pin-source",
            requested_at=datetime.now(UTC),
        )
    )
    stewardship.approve(
        ApproveOperation(
            operation_id=pin_request.operation_id,
            actor_id="pin-steward",
            decision=ApprovalDecision.APPROVE,
            reason="Pin confirmed.",
            decided_at=datetime.now(UTC),
        )
    )
    stewardship.apply(
        ApplyOperation(
            operation_id=pin_request.operation_id,
            actor_id="pin-steward",
            applied_at=datetime.now(UTC),
        )
    )
    assert canonical.snapshot(company_id).entity_version == 2

    unpin_preview = stewardship.preview(
        PreviewOperation(
            actor_id="unpin-steward",
            operation=UnpinOperation(source_record_id=source_id, company_id=company_id),
            reason_code="PIN_NO_LONGER_REQUIRED",
            justification="The temporary manual constraint is no longer required.",
            dual_control_required=False,
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    unpin_request = stewardship.request(
        RequestOperation(
            actor_id="unpin-steward",
            preview_token=unpin_preview.preview_token,
            idempotency_key="unpin-source",
            requested_at=datetime.now(UTC),
        )
    )
    stewardship.approve(
        ApproveOperation(
            operation_id=unpin_request.operation_id,
            actor_id="unpin-steward",
            decision=ApprovalDecision.APPROVE,
            reason="Unpin confirmed.",
            decided_at=datetime.now(UTC),
        )
    )
    stewardship.apply(
        ApplyOperation(
            operation_id=unpin_request.operation_id,
            actor_id="unpin-steward",
            applied_at=datetime.now(UTC),
        )
    )
    assert canonical.snapshot(company_id).entity_version == 3

    reverse_preview = stewardship.preview(
        PreviewOperation(
            actor_id="reverse-unpin-requester",
            operation=ReverseOperation(original_operation_id=unpin_request.operation_id),
            reason_code="RESTORE_PIN",
            justification="The pin was removed in error and must be restored.",
            dual_control_required=True,
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    reverse_request = stewardship.request(
        RequestOperation(
            actor_id="reverse-unpin-requester",
            preview_token=reverse_preview.preview_token,
            idempotency_key="reverse-unpin-source",
            requested_at=datetime.now(UTC),
        )
    )
    stewardship.approve(
        ApproveOperation(
            operation_id=reverse_request.operation_id,
            actor_id="reverse-unpin-approver",
            decision=ApprovalDecision.APPROVE,
            reason="Pin restoration reviewed.",
            decided_at=datetime.now(UTC),
        )
    )
    stewardship.apply(
        ApplyOperation(
            operation_id=reverse_request.operation_id,
            actor_id="reverse-unpin-approver",
            applied_at=datetime.now(UTC),
        )
    )

    assert canonical.snapshot(company_id).entity_version == 4
    with psycopg.connect(database_url) as connection:
        active_pins = connection.execute(
            "SELECT source_record_id, company_id FROM assignment_pin WHERE active"
        ).fetchall()
    assert active_pins == [(source_id, company_id)]


def test_merge_reversal_restores_redirected_company_and_assignments(database_url: str) -> None:
    canonical = PostgresCanonicalStore(database_url)
    survivor_id, survivor_source_id = create_company(canonical, "reverse-merge-a", "A plc")
    retired_id, retired_source_id = create_company(canonical, "reverse-merge-b", "B plc")
    stewardship = module(database_url)

    preview = stewardship.preview(
        PreviewOperation(
            actor_id="merge-requester",
            operation=MergeOperation(survivor_id, (retired_id,)),
            reason_code="DUPLICATE_ENTITY",
            justification="The entities were believed to be duplicates.",
            dual_control_required=True,
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    request = stewardship.request(
        RequestOperation(
            actor_id="merge-requester",
            preview_token=preview.preview_token,
            idempotency_key="merge-for-reversal",
            requested_at=datetime.now(UTC),
        )
    )
    stewardship.approve(
        ApproveOperation(
            request.operation_id,
            "merge-approver",
            ApprovalDecision.APPROVE,
            "Merge reviewed.",
            datetime.now(UTC),
        )
    )
    stewardship.apply(ApplyOperation(request.operation_id, "merge-approver", datetime.now(UTC)))

    reverse_preview = stewardship.preview(
        PreviewOperation(
            actor_id="merge-reverse-requester",
            operation=ReverseOperation(request.operation_id),
            reason_code="FALSE_MERGE",
            justification="Later authoritative evidence proves distinct legal entities.",
            dual_control_required=True,
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    reverse_request = stewardship.request(
        RequestOperation(
            actor_id="merge-reverse-requester",
            preview_token=reverse_preview.preview_token,
            idempotency_key="reverse-merge",
            requested_at=datetime.now(UTC),
        )
    )
    stewardship.approve(
        ApproveOperation(
            reverse_request.operation_id,
            "merge-reverse-approver",
            ApprovalDecision.APPROVE,
            "Reversal reviewed.",
            datetime.now(UTC),
        )
    )
    stewardship.apply(
        ApplyOperation(
            reverse_request.operation_id,
            "merge-reverse-approver",
            datetime.now(UTC),
        )
    )

    survivor = canonical.snapshot(survivor_id)
    restored = canonical.snapshot(retired_id)
    assert survivor.assigned_source_record_ids == (survivor_source_id,)
    assert restored.assigned_source_record_ids == (retired_source_id,)
    assert restored.retired_at is None
    assert restored.merged_into_company_id is None
    assert restored.profile.lifecycle_status == "active"


def test_stale_versions_expired_previews_and_cannot_links_fail_closed(
    database_url: str,
) -> None:
    canonical = PostgresCanonicalStore(database_url)
    survivor_id, _ = create_company(canonical, "guard-a", "Guard A plc")
    merged_id, _ = create_company(canonical, "guard-b", "Guard B plc")
    stewardship = module(database_url)

    expired = stewardship.preview(
        PreviewOperation(
            actor_id="guard-requester",
            operation=MergeOperation(survivor_id, (merged_id,)),
            reason_code="DUPLICATE_ENTITY",
            justification="Expired preview test.",
            dual_control_required=True,
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
    )
    with pytest.raises(PreviewExpired):
        stewardship.request(
            RequestOperation(
                actor_id="guard-requester",
                preview_token=expired.preview_token,
                idempotency_key="expired-merge",
                requested_at=datetime.now(UTC),
            )
        )

    preview = stewardship.preview(
        PreviewOperation(
            actor_id="guard-requester",
            operation=MergeOperation(survivor_id, (merged_id,)),
            reason_code="DUPLICATE_ENTITY",
            justification="Optimistic concurrency test.",
            dual_control_required=True,
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    tampered_token = ("A" if preview.preview_token[0] != "A" else "B") + preview.preview_token[1:]
    with pytest.raises(InvalidPreviewToken):
        stewardship.request(
            RequestOperation(
                actor_id="guard-requester",
                preview_token=tampered_token,
                idempotency_key="tampered-merge",
                requested_at=datetime.now(UTC),
            )
        )
    request = stewardship.request(
        RequestOperation(
            actor_id="guard-requester",
            preview_token=preview.preview_token,
            idempotency_key="stale-merge",
            requested_at=datetime.now(UTC),
        )
    )
    assign_source(canonical, survivor_id, 1, "guard-version-change")
    stewardship.approve(
        ApproveOperation(
            request.operation_id,
            "guard-approver",
            ApprovalDecision.APPROVE,
            "Approved before detecting the stale version.",
            datetime.now(UTC),
        )
    )
    with pytest.raises(ExpectedVersionConflict):
        stewardship.apply(ApplyOperation(request.operation_id, "guard-approver", datetime.now(UTC)))

    stale_preview = stewardship.preview(
        PreviewOperation(
            actor_id="guard-requester",
            operation=MergeOperation(survivor_id, (merged_id,)),
            reason_code="DUPLICATE_ENTITY",
            justification="Stale request preview test.",
            dual_control_required=True,
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    assign_source(canonical, survivor_id, 2, "guard-preview-change")
    with pytest.raises(PreviewConflict):
        stewardship.request(
            RequestOperation(
                actor_id="guard-requester",
                preview_token=stale_preview.preview_token,
                idempotency_key="stale-preview-request",
                requested_at=datetime.now(UTC),
            )
        )

    lower, higher = sorted((survivor_id, merged_id), key=str)
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO company_cannot_link (
                lower_company_id, higher_company_id, reason_code, active,
                created_by_actor_id, created_at
            ) VALUES (%s, %s, 'DISTINCT_LEGAL_ENTITIES', true, 'test', %s)
            """,
            (lower, higher, datetime.now(UTC)),
        )
    blocked = stewardship.preview(
        PreviewOperation(
            actor_id="guard-requester",
            operation=MergeOperation(survivor_id, (merged_id,)),
            reason_code="DUPLICATE_ENTITY",
            justification="Cannot-link test.",
            dual_control_required=True,
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    assert tuple(item.code for item in blocked.contradictions) == ("CANNOT_LINK",)
    with pytest.raises(ContradictionConflict):
        stewardship.request(
            RequestOperation(
                actor_id="guard-requester",
                preview_token=blocked.preview_token,
                idempotency_key="blocked-merge",
                requested_at=datetime.now(UTC),
            )
        )
