from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from typing import Any, cast
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.errors import CheckViolation, IntegrityError, UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from company_resolver.domain.errors import (
    ApprovalConflict,
    CompanyNotFound,
    ExpectedVersionConflict,
    IdempotencyConflict,
    InvariantViolation,
)
from company_resolver.domain.model import (
    CompanyIdentifier,
    CompanyProfile,
    IdentifierVerification,
)
from company_resolver.modules.stewardship.errors import (
    OperationNotFound,
    OperationStateConflict,
    PreviewConflict,
    PreviewExpired,
)
from company_resolver.modules.stewardship.model import (
    ApplyOperation,
    ApprovalDecision,
    ApproveOperation,
    AssignmentImpact,
    Contradiction,
    MergeOperation,
    OperationStatus,
    OperationType,
    OperationView,
    PinOperation,
    PreparedOperation,
    PreviewOperation,
    ReverseOperation,
    SplitOperation,
    StewardshipResult,
    UnpinOperation,
)

Row = dict[str, Any]


class PostgresStewardshipRepository:
    """PostgreSQL authority for preview-bound stewardship operations."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def prepare(self, operation_id: UUID, command: PreviewOperation) -> PreparedOperation:
        operation = command.operation
        with self._connect() as connection:
            if isinstance(operation, MergeOperation):
                return self._prepare_merge(connection, operation_id, command, operation)
            if isinstance(operation, SplitOperation):
                return self._prepare_split(connection, operation_id, command, operation)
            if isinstance(operation, PinOperation):
                return self._prepare_pin(connection, operation_id, command, operation, pin=True)
            if isinstance(operation, UnpinOperation):
                return self._prepare_pin(connection, operation_id, command, operation, pin=False)
            return self._prepare_reverse(connection, operation_id, command, operation)

    def _prepare_merge(
        self,
        connection: Connection[Row],
        operation_id: UUID,
        command: PreviewOperation,
        operation: MergeOperation,
    ) -> PreparedOperation:
        target_ids = (operation.survivor_company_id, *operation.merged_company_ids)
        companies = self._load_companies(connection, target_ids, lock=False)
        impacts = self._current_merge_impacts(connection, operation)
        return self._prepared(
            operation_id,
            command,
            OperationType.MERGE,
            operation,
            tuple(
                (company_id, cast(int, companies[company_id]["current_entity_version"]))
                for company_id in target_ids
            ),
            impacts,
            self._merge_contradictions(connection, companies, target_ids),
            self._state_hash(companies, impacts),
        )

    def _prepare_split(
        self,
        connection: Connection[Row],
        operation_id: UUID,
        command: PreviewOperation,
        operation: SplitOperation,
    ) -> PreparedOperation:
        new_company_id = operation.new_company_id or uuid4()
        prepared_operation = replace(operation, new_company_id=new_company_id)
        companies = self._load_companies(connection, (operation.source_company_id,), lock=False)
        rows = connection.execute(
            """
            SELECT assignment_id, source_record_id, company_id
            FROM source_company_assignment
            WHERE company_id = %s AND source_record_id = ANY(%s)
              AND assignment_status = 'active' AND valid_during @> now()
            ORDER BY source_record_id, assignment_id
            """,
            (operation.source_company_id, list(operation.source_record_ids)),
        ).fetchall()
        if len(rows) != len(operation.source_record_ids):
            raise PreviewConflict("split source records are not active assignments of the company")
        total_row = connection.execute(
            """
            SELECT count(*) AS count FROM source_company_assignment
            WHERE company_id = %s AND assignment_status = 'active' AND valid_during @> now()
            """,
            (operation.source_company_id,),
        ).fetchone()
        if total_row is None or cast(int, total_row["count"]) <= len(rows):
            raise InvariantViolation(
                "split must leave at least one assignment on the source company"
            )
        impacts = tuple(
            AssignmentImpact(
                assignment_id=cast(UUID, row["assignment_id"]),
                source_record_id=cast(UUID, row["source_record_id"]),
                from_company_id=operation.source_company_id,
                to_company_id=new_company_id,
            )
            for row in rows
        )
        pin_rows = connection.execute(
            """
            SELECT source_record_id FROM assignment_pin
            WHERE active AND source_record_id = ANY(%s)
            """,
            (list(operation.source_record_ids),),
        ).fetchall()
        contradictions = tuple(
            Contradiction(
                "PINNED_ASSIGNMENT",
                f"source record {row['source_record_id']} is pinned and must be unpinned first",
            )
            for row in pin_rows
        )
        expected = (
            (
                operation.source_company_id,
                cast(int, companies[operation.source_company_id]["current_entity_version"]),
            ),
        )
        return self._prepared(
            operation_id,
            command,
            OperationType.SPLIT,
            prepared_operation,
            expected,
            impacts,
            contradictions,
            self._state_hash(companies, impacts),
        )

    def _prepare_pin(
        self,
        connection: Connection[Row],
        operation_id: UUID,
        command: PreviewOperation,
        operation: PinOperation | UnpinOperation,
        *,
        pin: bool,
    ) -> PreparedOperation:
        companies = self._load_companies(connection, (operation.company_id,), lock=False)
        impacts = self._current_pin_impacts(connection, operation)
        if not impacts:
            raise PreviewConflict("source record is not actively assigned to the company")
        active_pin = connection.execute(
            """
            SELECT assignment_pin_id, company_id FROM assignment_pin
            WHERE source_record_id = %s AND active AND valid_during @> now()
            """,
            (operation.source_record_id,),
        ).fetchone()
        if pin and active_pin is not None:
            raise OperationStateConflict("source record already has an active pin")
        if not pin and (
            active_pin is None or cast(UUID, active_pin["company_id"]) != operation.company_id
        ):
            raise OperationStateConflict("source record is not pinned to the company")
        expected = (
            (
                operation.company_id,
                cast(int, companies[operation.company_id]["current_entity_version"]),
            ),
        )
        return self._prepared(
            operation_id,
            command,
            OperationType.PIN if pin else OperationType.UNPIN,
            operation,
            expected,
            impacts,
            (),
            self._state_hash(companies, impacts),
        )

    def _prepare_reverse(
        self,
        connection: Connection[Row],
        operation_id: UUID,
        command: PreviewOperation,
        operation: ReverseOperation,
    ) -> PreparedOperation:
        original = self._operation_row(connection, operation.original_operation_id, lock=False)
        if OperationStatus(cast(str, original["status"])) is not OperationStatus.APPLIED:
            raise OperationStateConflict("only an applied operation can be reversed")
        original_type = OperationType(cast(str, original["operation_type"]))
        if original_type is OperationType.REVERSE:
            raise OperationStateConflict("a reversal operation cannot itself be reversed")
        result = cast(Mapping[str, Any], original["result"])
        target_ids = tuple(
            UUID(str(item)) for item in cast(list[object], result["affected_company_ids"])
        )
        companies = self._load_companies(connection, target_ids, lock=False)
        original_payload = cast(Mapping[str, Any], original["operation_payload"])
        original_impacts = self._payload_impacts(original_payload)
        if original_type in {OperationType.MERGE, OperationType.SPLIT}:
            impacts = self._reverse_assignment_impacts(connection, original_impacts)
        else:
            impacts = self._current_pin_impacts_from_payload(connection, original_payload)
        expected = tuple(
            (company_id, cast(int, companies[company_id]["current_entity_version"]))
            for company_id in target_ids
        )
        return self._prepared(
            operation_id,
            command,
            OperationType.REVERSE,
            operation,
            expected,
            impacts,
            (),
            self._state_hash(companies, impacts),
            reverses_operation_id=operation.original_operation_id,
        )

    def _reverse_assignment_impacts(
        self,
        connection: Connection[Row],
        original_impacts: tuple[AssignmentImpact, ...],
    ) -> tuple[AssignmentImpact, ...]:
        reversed_impacts: list[AssignmentImpact] = []
        for impact in original_impacts:
            if impact.to_company_id is None:
                raise InvariantViolation("applied operation has no assignment destination")
            row = connection.execute(
                """
                SELECT assignment_id, source_record_id, company_id
                FROM source_company_assignment
                WHERE source_record_id = %s AND company_id = %s
                  AND assignment_status = 'active' AND valid_during @> now()
                """,
                (impact.source_record_id, impact.to_company_id),
            ).fetchone()
            if row is None:
                raise PreviewConflict("an assignment changed after the original operation")
            reversed_impacts.append(
                AssignmentImpact(
                    assignment_id=cast(UUID, row["assignment_id"]),
                    source_record_id=impact.source_record_id,
                    from_company_id=impact.to_company_id,
                    to_company_id=impact.from_company_id,
                )
            )
        return tuple(sorted(reversed_impacts, key=lambda item: str(item.source_record_id)))

    @staticmethod
    def _prepared(
        operation_id: UUID,
        command: PreviewOperation,
        operation_type: OperationType,
        operation: MergeOperation
        | SplitOperation
        | PinOperation
        | UnpinOperation
        | ReverseOperation,
        expected_versions: tuple[tuple[UUID, int], ...],
        impacts: tuple[AssignmentImpact, ...],
        contradictions: tuple[Contradiction, ...],
        before_state_hash: bytes,
        reverses_operation_id: UUID | None = None,
    ) -> PreparedOperation:
        return PreparedOperation(
            operation_id=operation_id,
            operation_type=operation_type,
            actor_id=command.actor_id,
            operation=operation,
            reason_code=command.reason_code,
            justification=command.justification,
            dual_control_required=command.dual_control_required,
            expires_at=command.expires_at,
            expected_versions=expected_versions,
            assignment_impacts=impacts,
            contradictions=contradictions,
            before_state_hash=before_state_hash,
            reverses_operation_id=reverses_operation_id,
        )

    def request(
        self,
        prepared: PreparedOperation,
        *,
        preview_hash: bytes,
        idempotency_key: str,
        request_hash: bytes,
        requested_at: object,
    ) -> OperationView:
        if not isinstance(requested_at, datetime):
            raise TypeError("requested_at must be a datetime")
        try:
            with self._connect() as connection:
                existing = connection.execute(
                    """
                    SELECT * FROM entity_operation
                    WHERE requester_actor_id = %s AND idempotency_key = %s
                    FOR UPDATE
                    """,
                    (prepared.actor_id, idempotency_key),
                ).fetchone()
                if existing is not None:
                    if bytes(existing["request_hash"]) != request_hash:
                        raise IdempotencyConflict(
                            "stewardship idempotency key was reused for a different request"
                        )
                    return self._view(existing)

                if requested_at > prepared.expires_at:
                    raise PreviewExpired("preview expired before request")
                self._validate_prepared_state(connection, prepared)
                payload = self._payload(prepared)
                connection.execute(
                    """
                    INSERT INTO entity_operation (
                        operation_id, operation_type, status, requester_actor_id,
                        dual_control_required, idempotency_key, request_hash, reason_code,
                        justification, preview_hash, preview_expires_at, before_state_hash,
                        expected_versions, requested_at, reverses_operation_id,
                        operation_payload
                    ) VALUES (
                        %s, %s, 'requested', %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s
                    )
                    """,
                    (
                        prepared.operation_id,
                        prepared.operation_type.value,
                        prepared.actor_id,
                        prepared.dual_control_required,
                        idempotency_key,
                        request_hash,
                        prepared.reason_code,
                        prepared.justification,
                        preview_hash,
                        prepared.expires_at,
                        prepared.before_state_hash,
                        Jsonb(
                            {
                                str(company_id): version
                                for company_id, version in prepared.expected_versions
                            }
                        ),
                        requested_at,
                        prepared.reverses_operation_id,
                        Jsonb(payload),
                    ),
                )
                for company_id, version in prepared.expected_versions:
                    connection.execute(
                        """
                        INSERT INTO entity_operation_target (
                            operation_id, company_id, expected_entity_version, target_role
                        ) VALUES (%s, %s, %s, %s)
                        """,
                        (
                            prepared.operation_id,
                            company_id,
                            version,
                            self._target_role(prepared, company_id),
                        ),
                    )
                for impact in prepared.assignment_impacts:
                    connection.execute(
                        """
                        INSERT INTO entity_operation_assignment (
                            operation_id, assignment_id, from_company_id, to_company_id
                        ) VALUES (%s, %s, %s, %s)
                        """,
                        (
                            prepared.operation_id,
                            impact.assignment_id,
                            impact.from_company_id,
                            (
                                None
                                if prepared.operation_type is OperationType.SPLIT
                                else impact.to_company_id
                            ),
                        ),
                    )
                row = connection.execute(
                    "SELECT * FROM entity_operation WHERE operation_id = %s",
                    (prepared.operation_id,),
                ).fetchone()
                if row is None:
                    raise OperationNotFound(str(prepared.operation_id))
                return self._view(row)
        except (IdempotencyConflict, PreviewConflict, PreviewExpired):
            raise
        except UniqueViolation as error:
            raise IdempotencyConflict(
                "stewardship idempotency key was reused for a different request"
            ) from error
        except IntegrityError as error:
            raise InvariantViolation("stewardship request invariant rejected the write") from error

    def approve(self, command: ApproveOperation) -> OperationView:
        try:
            with self._connect() as connection:
                operation = self._operation_row(connection, command.operation_id, lock=True)
                status = OperationStatus(cast(str, operation["status"]))
                if status in {OperationStatus.APPROVED, OperationStatus.REJECTED}:
                    existing = connection.execute(
                        """
                        SELECT decision, reason FROM entity_operation_approval
                        WHERE operation_id = %s AND approver_actor_id = %s
                        """,
                        (command.operation_id, command.actor_id),
                    ).fetchone()
                    if (
                        existing is not None
                        and cast(str, existing["decision"]) == command.decision.value
                        and cast(str, existing["reason"]) == command.reason
                    ):
                        return self._view(operation)
                    raise OperationStateConflict(f"operation is already {status.value}")
                if status is not OperationStatus.REQUESTED:
                    raise OperationStateConflict(
                        f"operation in {status.value} state cannot be approved"
                    )
                if command.decided_at > cast(datetime, operation["preview_expires_at"]):
                    raise PreviewExpired("preview expired before approval")
                connection.execute(
                    """
                    INSERT INTO entity_operation_approval (
                        operation_id, approver_actor_id, decision, reason, decided_at
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        command.operation_id,
                        command.actor_id,
                        command.decision.value,
                        command.reason,
                        command.decided_at,
                    ),
                )
                new_status = (
                    OperationStatus.APPROVED
                    if command.decision is ApprovalDecision.APPROVE
                    else OperationStatus.REJECTED
                )
                updated = connection.execute(
                    "UPDATE entity_operation SET status = %s WHERE operation_id = %s RETURNING *",
                    (new_status.value, command.operation_id),
                ).fetchone()
                if updated is None:
                    raise OperationNotFound(str(command.operation_id))
                return self._view(updated)
        except (OperationNotFound, OperationStateConflict, PreviewExpired):
            raise
        except CheckViolation as error:
            if error.diag.constraint_name == "entity_operation_distinct_approver":
                raise ApprovalConflict(
                    "requester cannot approve a dual-control operation"
                ) from error
            raise InvariantViolation("approval invariant rejected the decision") from error
        except UniqueViolation as error:
            raise ApprovalConflict("approver already decided this operation") from error
        except IntegrityError as error:
            raise InvariantViolation("approval invariant rejected the decision") from error

    def apply(self, command: ApplyOperation) -> StewardshipResult:
        try:
            with self._connect() as connection:
                operation_row = self._operation_row(connection, command.operation_id, lock=True)
                operation_type = OperationType(cast(str, operation_row["operation_type"]))
                status = OperationStatus(cast(str, operation_row["status"]))
                if status is OperationStatus.APPLIED:
                    return self._result(operation_row, replayed=True)
                if status is not OperationStatus.APPROVED:
                    raise OperationStateConflict(
                        f"operation in {status.value} state cannot be applied"
                    )
                if command.applied_at > cast(datetime, operation_row["preview_expires_at"]):
                    raise PreviewExpired("preview expired before application")
                if operation_type is OperationType.MERGE:
                    decision_id, target_ids, event_ids = self._apply_merge(
                        connection, operation_row, command
                    )
                elif operation_type is OperationType.SPLIT:
                    decision_id, target_ids, event_ids = self._apply_split(
                        connection, operation_row, command
                    )
                elif operation_type is OperationType.PIN:
                    decision_id, target_ids, event_ids = self._apply_pin(
                        connection, operation_row, command, pin=True
                    )
                elif operation_type is OperationType.UNPIN:
                    decision_id, target_ids, event_ids = self._apply_pin(
                        connection, operation_row, command, pin=False
                    )
                elif operation_type is OperationType.REVERSE:
                    decision_id, target_ids, event_ids = self._apply_reverse(
                        connection, operation_row, command
                    )
                else:
                    raise InvariantViolation("unsupported stewardship operation")
                result_document = {
                    "affected_company_ids": [str(item) for item in target_ids],
                    "outbox_event_ids": [str(item) for item in event_ids],
                }
                updated = connection.execute(
                    """
                    UPDATE entity_operation
                    SET status = 'applied', effective_at = %s, applied_at = %s,
                        applied_decision_id = %s, applied_by_actor_id = %s, result = %s
                    WHERE operation_id = %s
                    RETURNING *
                    """,
                    (
                        command.applied_at,
                        command.applied_at,
                        decision_id,
                        command.actor_id,
                        Jsonb(result_document),
                        command.operation_id,
                    ),
                ).fetchone()
                if updated is None:
                    raise OperationNotFound(str(command.operation_id))
                return self._result(updated, replayed=False)
        except (
            ExpectedVersionConflict,
            OperationNotFound,
            OperationStateConflict,
            PreviewExpired,
        ):
            raise
        except IntegrityError as error:
            raise InvariantViolation(
                "stewardship application invariant rejected the change"
            ) from error

    def _apply_merge(
        self, connection: Connection[Row], operation_row: Row, command: ApplyOperation
    ) -> tuple[UUID, tuple[UUID, ...], list[UUID]]:
        payload = cast(Mapping[str, Any], operation_row["operation_payload"])
        survivor_id = UUID(str(payload["survivor_company_id"]))
        merged_ids = tuple(
            UUID(str(item)) for item in cast(list[object], payload["merged_company_ids"])
        )
        target_ids = (survivor_id, *merged_ids)
        companies = self._lock_expected_companies(connection, operation_row, target_ids)
        impacts = self._load_impacts(connection, cast(UUID, operation_row["operation_id"]))
        self._validate_active_assignments(connection, impacts)
        decision_id = self._insert_decision(
            connection,
            operation_row,
            command.actor_id,
            command.applied_at,
            source_record_id=(impacts[0].source_record_id if impacts else None),
            candidate_company_id=survivor_id,
        )
        survivor_version = cast(int, companies[survivor_id]["current_entity_version"]) + 1
        for impact in impacts:
            self._close_assignment(connection, impact.assignment_id, command.applied_at)
            self._insert_assignment(
                connection,
                source_record_id=impact.source_record_id,
                company_id=survivor_id,
                decision_id=decision_id,
                entity_version=survivor_version,
                effective_at=command.applied_at,
            )
        self._bump_company(
            connection,
            survivor_id,
            source_operation_id=command.operation_id,
            source_decision_id=decision_id,
            effective_at=command.applied_at,
        )
        event_ids = [
            self._insert_event(
                connection,
                survivor_id,
                survivor_version,
                "canonical.companies.merged.v1",
                command.operation_id,
                command.applied_at,
            )
        ]
        for company_id in merged_ids:
            new_version = cast(int, companies[company_id]["current_entity_version"]) + 1
            self._bump_company(
                connection,
                company_id,
                source_operation_id=command.operation_id,
                source_decision_id=decision_id,
                effective_at=command.applied_at,
                lifecycle_status="merged",
                retired_at=command.applied_at,
                merged_into_company_id=survivor_id,
            )
            event_ids.append(
                self._insert_event(
                    connection,
                    company_id,
                    new_version,
                    "canonical.company.redirected.v1",
                    command.operation_id,
                    command.applied_at,
                )
            )
        return decision_id, target_ids, event_ids

    def _apply_split(
        self, connection: Connection[Row], operation_row: Row, command: ApplyOperation
    ) -> tuple[UUID, tuple[UUID, ...], list[UUID]]:
        payload = cast(Mapping[str, Any], operation_row["operation_payload"])
        source_company_id = UUID(str(payload["source_company_id"]))
        new_company_id = UUID(str(payload["new_company_id"]))
        companies = self._lock_expected_companies(connection, operation_row, (source_company_id,))
        impacts = self._payload_impacts(payload)
        self._validate_active_assignments(connection, impacts)
        profile = self._profile_from_payload(
            cast(Mapping[str, Any], payload["new_company_profile"])
        )
        connection.execute(
            """
            INSERT INTO canonical_company (
                company_id, current_entity_version, created_at, updated_at,
                residency_partition, security_classification
            ) VALUES (%s, 1, %s, %s, %s, %s)
            """,
            (
                new_company_id,
                command.applied_at,
                command.applied_at,
                profile.residency_partition,
                profile.security_classification,
            ),
        )
        decision_id = self._insert_decision(
            connection,
            operation_row,
            command.actor_id,
            command.applied_at,
            source_record_id=impacts[0].source_record_id,
            candidate_company_id=new_company_id,
        )
        source_version = cast(int, companies[source_company_id]["current_entity_version"]) + 1
        self._bump_company(
            connection,
            source_company_id,
            source_operation_id=command.operation_id,
            source_decision_id=decision_id,
            effective_at=command.applied_at,
        )
        self._create_split_company(
            connection,
            new_company_id,
            profile,
            source_operation_id=command.operation_id,
            source_decision_id=decision_id,
            source_record_id=impacts[0].source_record_id,
            effective_at=command.applied_at,
        )
        for impact in impacts:
            self._close_assignment(connection, impact.assignment_id, command.applied_at)
            self._insert_assignment(
                connection,
                source_record_id=impact.source_record_id,
                company_id=new_company_id,
                decision_id=decision_id,
                entity_version=1,
                effective_at=command.applied_at,
            )
            connection.execute(
                """
                UPDATE entity_operation_assignment SET to_company_id = %s
                WHERE operation_id = %s AND assignment_id = %s
                """,
                (new_company_id, command.operation_id, impact.assignment_id),
            )
        return (
            decision_id,
            (source_company_id, new_company_id),
            [
                self._insert_event(
                    connection,
                    source_company_id,
                    source_version,
                    "canonical.company.split.v1",
                    command.operation_id,
                    command.applied_at,
                ),
                self._insert_event(
                    connection,
                    new_company_id,
                    1,
                    "canonical.company.created_by_split.v1",
                    command.operation_id,
                    command.applied_at,
                ),
            ],
        )

    def _apply_pin(
        self,
        connection: Connection[Row],
        operation_row: Row,
        command: ApplyOperation,
        *,
        pin: bool,
    ) -> tuple[UUID, tuple[UUID, ...], list[UUID]]:
        payload = cast(Mapping[str, Any], operation_row["operation_payload"])
        source_record_id = UUID(str(payload["source_record_id"]))
        company_id = UUID(str(payload["company_id"]))
        companies = self._lock_expected_companies(connection, operation_row, (company_id,))
        impacts = self._payload_impacts(payload)
        self._validate_active_assignments(connection, impacts)
        decision_id = self._insert_decision(
            connection,
            operation_row,
            command.actor_id,
            command.applied_at,
            source_record_id=source_record_id,
            candidate_company_id=company_id,
        )
        if pin:
            existing = connection.execute(
                "SELECT 1 FROM assignment_pin WHERE source_record_id = %s AND active",
                (source_record_id,),
            ).fetchone()
            if existing is not None:
                raise PreviewConflict("source record already has an active pin")
            connection.execute(
                """
                INSERT INTO assignment_pin (
                    source_record_id, company_id, decision_id, active, valid_during,
                    created_by_actor_id, created_at
                ) VALUES (%s, %s, %s, true, tstzrange(%s, NULL, '[)'), %s, %s)
                """,
                (
                    source_record_id,
                    company_id,
                    decision_id,
                    command.applied_at,
                    command.actor_id,
                    command.applied_at,
                ),
            )
            event_type = "canonical.assignment.pinned.v1"
        else:
            updated = connection.execute(
                """
                UPDATE assignment_pin
                SET active = false,
                    valid_during = tstzrange(lower(valid_during), %s, '[)')
                WHERE source_record_id = %s AND company_id = %s AND active
                  AND lower(valid_during) < %s
                """,
                (command.applied_at, source_record_id, company_id, command.applied_at),
            ).rowcount
            if updated != 1:
                raise PreviewConflict("active pin changed after request")
            event_type = "canonical.assignment.unpinned.v1"
        new_version = cast(int, companies[company_id]["current_entity_version"]) + 1
        self._bump_company(
            connection,
            company_id,
            source_operation_id=command.operation_id,
            source_decision_id=decision_id,
            effective_at=command.applied_at,
        )
        return (
            decision_id,
            (company_id,),
            [
                self._insert_event(
                    connection,
                    company_id,
                    new_version,
                    event_type,
                    command.operation_id,
                    command.applied_at,
                )
            ],
        )

    def _apply_reverse(
        self, connection: Connection[Row], operation_row: Row, command: ApplyOperation
    ) -> tuple[UUID, tuple[UUID, ...], list[UUID]]:
        original_id = cast(UUID | None, operation_row["reverses_operation_id"])
        if original_id is None:
            raise InvariantViolation("reversal does not reference an original operation")
        original = self._operation_row(connection, original_id, lock=True)
        if OperationStatus(cast(str, original["status"])) is not OperationStatus.APPLIED:
            raise OperationStateConflict("original operation is no longer reversible")
        original_type = OperationType(cast(str, original["operation_type"]))
        target_ids = tuple(
            company_id for company_id, _version in self._view(operation_row).expected_versions
        )
        companies = self._lock_expected_companies(connection, operation_row, target_ids)
        payload = cast(Mapping[str, Any], operation_row["operation_payload"])
        impacts = self._payload_impacts(payload)
        self._validate_active_assignments(connection, impacts)
        decision_id = self._insert_decision(
            connection,
            operation_row,
            command.actor_id,
            command.applied_at,
            source_record_id=(impacts[0].source_record_id if impacts else None),
            candidate_company_id=(impacts[0].to_company_id if impacts else target_ids[0]),
        )
        if original_type in {OperationType.MERGE, OperationType.SPLIT}:
            new_versions = {
                company_id: cast(int, companies[company_id]["current_entity_version"]) + 1
                for company_id in target_ids
            }
            for impact in impacts:
                if impact.to_company_id is None:
                    raise InvariantViolation("reversal assignment has no destination")
                self._close_assignment(connection, impact.assignment_id, command.applied_at)
                self._insert_assignment(
                    connection,
                    source_record_id=impact.source_record_id,
                    company_id=impact.to_company_id,
                    decision_id=decision_id,
                    entity_version=new_versions[impact.to_company_id],
                    effective_at=command.applied_at,
                )
            original_payload = cast(Mapping[str, Any], original["operation_payload"])
            if original_type is OperationType.SPLIT:
                source_company_id = UUID(str(original_payload["source_company_id"]))
                new_company_id = UUID(str(original_payload["new_company_id"]))
                self._bump_company(
                    connection,
                    source_company_id,
                    source_operation_id=command.operation_id,
                    source_decision_id=decision_id,
                    effective_at=command.applied_at,
                )
                self._bump_company(
                    connection,
                    new_company_id,
                    source_operation_id=command.operation_id,
                    source_decision_id=decision_id,
                    effective_at=command.applied_at,
                    lifecycle_status="merged",
                    retired_at=command.applied_at,
                    merged_into_company_id=source_company_id,
                )
            else:
                survivor_id = UUID(str(original_payload["survivor_company_id"]))
                merged_ids = tuple(
                    UUID(str(item))
                    for item in cast(list[object], original_payload["merged_company_ids"])
                )
                self._bump_company(
                    connection,
                    survivor_id,
                    source_operation_id=command.operation_id,
                    source_decision_id=decision_id,
                    effective_at=command.applied_at,
                )
                for company_id in merged_ids:
                    self._restore_company(
                        connection,
                        company_id,
                        source_operation_id=command.operation_id,
                        source_decision_id=decision_id,
                        effective_at=command.applied_at,
                    )
        else:
            self._reverse_pin_change(
                connection, original, operation_row, decision_id, command.applied_at
            )
            for company_id in target_ids:
                self._bump_company(
                    connection,
                    company_id,
                    source_operation_id=command.operation_id,
                    source_decision_id=decision_id,
                    effective_at=command.applied_at,
                )
        connection.execute(
            "UPDATE entity_operation SET status = 'reversed' WHERE operation_id = %s",
            (original_id,),
        )
        event_ids = [
            self._insert_event(
                connection,
                company_id,
                cast(int, companies[company_id]["current_entity_version"]) + 1,
                "canonical.stewardship.reversed.v1",
                command.operation_id,
                command.applied_at,
            )
            for company_id in target_ids
        ]
        return decision_id, target_ids, event_ids

    @staticmethod
    def _reverse_pin_change(
        connection: Connection[Row],
        original: Row,
        reversal: Row,
        decision_id: UUID,
        effective_at: datetime,
    ) -> None:
        payload = cast(Mapping[str, Any], original["operation_payload"])
        source_record_id = UUID(str(payload["source_record_id"]))
        company_id = UUID(str(payload["company_id"]))
        original_type = OperationType(cast(str, original["operation_type"]))
        if original_type is OperationType.PIN:
            updated = connection.execute(
                """
                UPDATE assignment_pin
                SET active = false,
                    valid_during = tstzrange(lower(valid_during), %s, '[)')
                WHERE source_record_id = %s AND company_id = %s AND active
                  AND lower(valid_during) < %s
                """,
                (effective_at, source_record_id, company_id, effective_at),
            ).rowcount
            if updated != 1:
                raise PreviewConflict("pin changed after reversal request")
        elif original_type is OperationType.UNPIN:
            connection.execute(
                """
                INSERT INTO assignment_pin (
                    source_record_id, company_id, decision_id, active, valid_during,
                    created_by_actor_id, created_at
                ) VALUES (%s, %s, %s, true, tstzrange(%s, NULL, '[)'), %s, %s)
                """,
                (
                    source_record_id,
                    company_id,
                    decision_id,
                    effective_at,
                    cast(str, reversal["requester_actor_id"]),
                    effective_at,
                ),
            )
        else:
            raise InvariantViolation("operation does not contain a reversible pin change")

    def _lock_expected_companies(
        self, connection: Connection[Row], operation_row: Row, company_ids: Sequence[UUID]
    ) -> dict[UUID, Row]:
        companies = self._load_companies(connection, company_ids, lock=True)
        expected = cast(Mapping[str, Any], operation_row["expected_versions"])
        for company_id in company_ids:
            actual_version = cast(int, companies[company_id]["current_entity_version"])
            expected_version = int(expected[str(company_id)])
            if actual_version != expected_version:
                raise ExpectedVersionConflict(
                    f"expected version {expected_version}, found {actual_version} "
                    f"for company {company_id}"
                )
        return companies

    def _validate_prepared_state(
        self, connection: Connection[Row], prepared: PreparedOperation
    ) -> None:
        target_ids = tuple(company_id for company_id, _version in prepared.expected_versions)
        companies = self._load_companies(connection, target_ids, lock=True)
        for company_id, expected_version in prepared.expected_versions:
            actual_version = cast(int, companies[company_id]["current_entity_version"])
            if actual_version != expected_version:
                raise PreviewConflict(
                    f"preview expected version {expected_version}, found {actual_version}"
                )
        operation = prepared.operation
        if isinstance(operation, MergeOperation):
            current_impacts = self._current_merge_impacts(connection, operation)
        elif isinstance(operation, SplitOperation):
            current_impacts = self._current_split_impacts(connection, operation)
        elif isinstance(operation, (PinOperation, UnpinOperation)):
            current_impacts = self._current_pin_impacts(connection, operation)
        else:
            current_impacts = self._current_reverse_impacts(connection, prepared)
        if current_impacts != prepared.assignment_impacts:
            raise PreviewConflict("assignments changed after preview")
        if isinstance(operation, (PinOperation, UnpinOperation)):
            active_pin = connection.execute(
                """
                SELECT company_id FROM assignment_pin
                WHERE source_record_id = %s AND active AND valid_during @> now()
                """,
                (operation.source_record_id,),
            ).fetchone()
            if isinstance(operation, PinOperation) and active_pin is not None:
                raise PreviewConflict("pin state changed after preview")
            if isinstance(operation, UnpinOperation) and (
                active_pin is None or cast(UUID, active_pin["company_id"]) != operation.company_id
            ):
                raise PreviewConflict("pin state changed after preview")
        if self._state_hash(companies, current_impacts) != prepared.before_state_hash:
            raise PreviewConflict("identity state changed after preview")

    def _current_merge_impacts(
        self, connection: Connection[Row], operation: MergeOperation
    ) -> tuple[AssignmentImpact, ...]:
        rows = connection.execute(
            """
            SELECT assignment_id, source_record_id, company_id
            FROM source_company_assignment
            WHERE company_id = ANY(%s) AND assignment_status = 'active'
              AND valid_during @> now()
            ORDER BY source_record_id, assignment_id
            """,
            (list(operation.merged_company_ids),),
        ).fetchall()
        return tuple(
            AssignmentImpact(
                assignment_id=cast(UUID, row["assignment_id"]),
                source_record_id=cast(UUID, row["source_record_id"]),
                from_company_id=cast(UUID, row["company_id"]),
                to_company_id=operation.survivor_company_id,
            )
            for row in rows
        )

    def _current_split_impacts(
        self, connection: Connection[Row], operation: SplitOperation
    ) -> tuple[AssignmentImpact, ...]:
        if operation.new_company_id is None:
            raise InvariantViolation("prepared split has no new company id")
        rows = connection.execute(
            """
            SELECT assignment_id, source_record_id, company_id
            FROM source_company_assignment
            WHERE company_id = %s AND source_record_id = ANY(%s)
              AND assignment_status = 'active' AND valid_during @> now()
            ORDER BY source_record_id, assignment_id
            """,
            (operation.source_company_id, list(operation.source_record_ids)),
        ).fetchall()
        return tuple(
            AssignmentImpact(
                assignment_id=cast(UUID, row["assignment_id"]),
                source_record_id=cast(UUID, row["source_record_id"]),
                from_company_id=operation.source_company_id,
                to_company_id=operation.new_company_id,
            )
            for row in rows
        )

    def _current_pin_impacts(
        self, connection: Connection[Row], operation: PinOperation | UnpinOperation
    ) -> tuple[AssignmentImpact, ...]:
        row = connection.execute(
            """
            SELECT assignment_id, source_record_id, company_id
            FROM source_company_assignment
            WHERE source_record_id = %s AND company_id = %s
              AND assignment_status = 'active' AND valid_during @> now()
            """,
            (operation.source_record_id, operation.company_id),
        ).fetchone()
        if row is None:
            return ()
        return (
            AssignmentImpact(
                assignment_id=cast(UUID, row["assignment_id"]),
                source_record_id=operation.source_record_id,
                from_company_id=operation.company_id,
                to_company_id=operation.company_id,
            ),
        )

    def _current_pin_impacts_from_payload(
        self, connection: Connection[Row], payload: Mapping[str, Any]
    ) -> tuple[AssignmentImpact, ...]:
        operation = PinOperation(
            source_record_id=UUID(str(payload["source_record_id"])),
            company_id=UUID(str(payload["company_id"])),
        )
        return self._current_pin_impacts(connection, operation)

    def _current_reverse_impacts(
        self, connection: Connection[Row], prepared: PreparedOperation
    ) -> tuple[AssignmentImpact, ...]:
        current: list[AssignmentImpact] = []
        for impact in prepared.assignment_impacts:
            row = connection.execute(
                """
                SELECT assignment_id, source_record_id, company_id
                FROM source_company_assignment
                WHERE source_record_id = %s AND company_id = %s
                  AND assignment_status = 'active' AND valid_during @> now()
                """,
                (impact.source_record_id, impact.from_company_id),
            ).fetchone()
            if row is None:
                raise PreviewConflict("an assignment changed after reversal preview")
            current.append(
                AssignmentImpact(
                    assignment_id=cast(UUID, row["assignment_id"]),
                    source_record_id=impact.source_record_id,
                    from_company_id=impact.from_company_id,
                    to_company_id=impact.to_company_id,
                )
            )
        return tuple(current)

    def _load_companies(
        self,
        connection: Connection[Row],
        company_ids: Sequence[UUID],
        *,
        lock: bool,
    ) -> dict[UUID, Row]:
        if lock:
            rows = connection.execute(
                "SELECT * FROM canonical_company WHERE company_id = ANY(%s) "
                "ORDER BY company_id FOR UPDATE",
                (list(company_ids),),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM canonical_company WHERE company_id = ANY(%s) ORDER BY company_id",
                (list(company_ids),),
            ).fetchall()
        companies = {cast(UUID, row["company_id"]): row for row in rows}
        for company_id in company_ids:
            if company_id not in companies:
                raise CompanyNotFound(str(company_id))
        return companies

    def _merge_contradictions(
        self,
        connection: Connection[Row],
        companies: Mapping[UUID, Row],
        target_ids: Sequence[UUID],
    ) -> tuple[Contradiction, ...]:
        contradictions: list[Contradiction] = []
        residency = {cast(str, companies[item]["residency_partition"]) for item in target_ids}
        classifications = {
            cast(str, companies[item]["security_classification"]) for item in target_ids
        }
        if len(residency) > 1:
            contradictions.append(
                Contradiction("RESIDENCY_MISMATCH", "merge targets span residency partitions")
            )
        if len(classifications) > 1:
            contradictions.append(
                Contradiction(
                    "CLASSIFICATION_MISMATCH",
                    "merge targets have different security classifications",
                )
            )
        if any(companies[item]["retired_at"] is not None for item in target_ids):
            contradictions.append(
                Contradiction("RETIRED_COMPANY", "a merge target is already retired")
            )
        cannot_links = connection.execute(
            """
            SELECT lower_company_id, higher_company_id
            FROM company_cannot_link
            WHERE active AND lower_company_id = ANY(%s) AND higher_company_id = ANY(%s)
            ORDER BY lower_company_id, higher_company_id
            """,
            (list(target_ids), list(target_ids)),
        ).fetchall()
        contradictions.extend(
            Contradiction(
                "CANNOT_LINK",
                (
                    f"companies {row['lower_company_id']} and "
                    f"{row['higher_company_id']} cannot be linked"
                ),
            )
            for row in cannot_links
        )
        return tuple(contradictions)

    @staticmethod
    def _state_hash(companies: Mapping[UUID, Row], impacts: tuple[AssignmentImpact, ...]) -> bytes:
        document = {
            "companies": [
                {
                    "company_id": str(company_id),
                    "version": companies[company_id]["current_entity_version"],
                    "retired_at": (
                        cast(datetime, companies[company_id]["retired_at"]).isoformat()
                        if companies[company_id]["retired_at"] is not None
                        else None
                    ),
                    "merged_into": (
                        str(companies[company_id]["merged_into_company_id"])
                        if companies[company_id]["merged_into_company_id"] is not None
                        else None
                    ),
                }
                for company_id in sorted(companies, key=str)
            ],
            "assignments": [
                {
                    "assignment_id": str(item.assignment_id),
                    "source_record_id": str(item.source_record_id),
                    "from_company_id": str(item.from_company_id),
                    "to_company_id": str(item.to_company_id),
                }
                for item in impacts
            ],
        }
        return sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).digest()

    @staticmethod
    def _payload(prepared: PreparedOperation) -> dict[str, object]:
        operation = prepared.operation
        if isinstance(operation, MergeOperation):
            document: dict[str, object] = {
                "survivor_company_id": str(operation.survivor_company_id),
                "merged_company_ids": [str(item) for item in operation.merged_company_ids],
            }
        elif isinstance(operation, SplitOperation):
            document = {
                "source_company_id": str(operation.source_company_id),
                "source_record_ids": [str(item) for item in operation.source_record_ids],
                "new_company_id": str(operation.new_company_id),
                "new_company_profile": PostgresStewardshipRepository._profile_payload(
                    operation.new_company_profile
                ),
            }
        elif isinstance(operation, (PinOperation, UnpinOperation)):
            document = {
                "source_record_id": str(operation.source_record_id),
                "company_id": str(operation.company_id),
            }
        else:
            document = {"original_operation_id": str(operation.original_operation_id)}
        document["assignment_impacts"] = [
            {
                "assignment_id": str(item.assignment_id),
                "source_record_id": str(item.source_record_id),
                "from_company_id": str(item.from_company_id),
                "to_company_id": str(item.to_company_id) if item.to_company_id else None,
            }
            for item in prepared.assignment_impacts
        ]
        return document

    @staticmethod
    def _target_role(prepared: PreparedOperation, company_id: UUID) -> str:
        operation = prepared.operation
        if isinstance(operation, MergeOperation):
            return "survivor" if company_id == operation.survivor_company_id else "merged"
        if isinstance(operation, SplitOperation):
            return "source"
        if isinstance(operation, (PinOperation, UnpinOperation)):
            return "assigned"
        return "reversal_target"

    @staticmethod
    def _payload_impacts(payload: Mapping[str, Any]) -> tuple[AssignmentImpact, ...]:
        return tuple(
            AssignmentImpact(
                assignment_id=UUID(str(item["assignment_id"])),
                source_record_id=UUID(str(item["source_record_id"])),
                from_company_id=UUID(str(item["from_company_id"])),
                to_company_id=(
                    UUID(str(item["to_company_id"])) if item["to_company_id"] is not None else None
                ),
            )
            for item in cast(list[Mapping[str, Any]], payload["assignment_impacts"])
        )

    @staticmethod
    def _profile_payload(profile: CompanyProfile) -> dict[str, object]:
        return {
            "preferred_legal_name": profile.preferred_legal_name,
            "jurisdiction_code": profile.jurisdiction_code,
            "legal_form_code": profile.legal_form_code,
            "lifecycle_status": profile.lifecycle_status,
            "survivorship_ruleset_version": profile.survivorship_ruleset_version,
            "residency_partition": profile.residency_partition,
            "security_classification": profile.security_classification,
            "identifiers": [
                {
                    "identifier_type": item.identifier_type,
                    "normalized_value": item.normalized_value,
                    "raw_value": item.raw_value,
                    "authority": item.authority,
                    "jurisdiction_code": item.jurisdiction_code,
                    "verification_status": item.verification_status.value,
                    "is_authoritative": item.is_authoritative,
                }
                for item in profile.identifiers
            ],
        }

    @staticmethod
    def _profile_from_payload(document: Mapping[str, Any]) -> CompanyProfile:
        return CompanyProfile(
            preferred_legal_name=str(document["preferred_legal_name"]),
            jurisdiction_code=(
                str(document["jurisdiction_code"])
                if document["jurisdiction_code"] is not None
                else None
            ),
            legal_form_code=(
                str(document["legal_form_code"])
                if document["legal_form_code"] is not None
                else None
            ),
            lifecycle_status=str(document["lifecycle_status"]),
            survivorship_ruleset_version=str(document["survivorship_ruleset_version"]),
            residency_partition=str(document["residency_partition"]),
            security_classification=str(document["security_classification"]),
            identifiers=tuple(
                CompanyIdentifier(
                    identifier_type=str(item["identifier_type"]),
                    normalized_value=str(item["normalized_value"]),
                    raw_value=str(item["raw_value"]),
                    authority=(str(item["authority"]) if item["authority"] else None),
                    jurisdiction_code=(
                        str(item["jurisdiction_code"]) if item["jurisdiction_code"] else None
                    ),
                    verification_status=IdentifierVerification(str(item["verification_status"])),
                    is_authoritative=bool(item["is_authoritative"]),
                )
                for item in cast(list[Mapping[str, Any]], document["identifiers"])
            ),
        )

    def _operation_row(self, connection: Connection[Row], operation_id: UUID, *, lock: bool) -> Row:
        if lock:
            row = connection.execute(
                "SELECT * FROM entity_operation WHERE operation_id = %s FOR UPDATE",
                (operation_id,),
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT * FROM entity_operation WHERE operation_id = %s",
                (operation_id,),
            ).fetchone()
        if row is None:
            raise OperationNotFound(str(operation_id))
        return row

    @staticmethod
    def _view(row: Row) -> OperationView:
        expected = cast(Mapping[str, Any], row["expected_versions"])
        return OperationView(
            operation_id=cast(UUID, row["operation_id"]),
            operation_type=OperationType(cast(str, row["operation_type"])),
            status=OperationStatus(cast(str, row["status"])),
            requester_actor_id=cast(str, row["requester_actor_id"]),
            dual_control_required=cast(bool, row["dual_control_required"]),
            expected_versions=tuple(
                sorted(
                    ((UUID(company_id), int(version)) for company_id, version in expected.items()),
                    key=lambda item: str(item[0]),
                )
            ),
            requested_at=cast(datetime, row["requested_at"]),
            reverses_operation_id=cast(UUID | None, row["reverses_operation_id"]),
        )

    def _load_impacts(
        self, connection: Connection[Row], operation_id: UUID
    ) -> tuple[AssignmentImpact, ...]:
        rows = connection.execute(
            """
            SELECT oa.assignment_id, a.source_record_id, oa.from_company_id, oa.to_company_id
            FROM entity_operation_assignment oa
            JOIN source_company_assignment a ON a.assignment_id = oa.assignment_id
            WHERE oa.operation_id = %s
            ORDER BY a.source_record_id, oa.assignment_id
            """,
            (operation_id,),
        ).fetchall()
        return tuple(
            AssignmentImpact(
                assignment_id=cast(UUID, row["assignment_id"]),
                source_record_id=cast(UUID, row["source_record_id"]),
                from_company_id=cast(UUID, row["from_company_id"]),
                to_company_id=cast(UUID | None, row["to_company_id"]),
            )
            for row in rows
        )

    @staticmethod
    def _validate_active_assignments(
        connection: Connection[Row], impacts: tuple[AssignmentImpact, ...]
    ) -> None:
        if not impacts:
            return
        rows = connection.execute(
            """
            SELECT assignment_id, company_id
            FROM source_company_assignment
            WHERE assignment_id = ANY(%s) AND assignment_status = 'active'
              AND valid_during @> now()
            ORDER BY assignment_id
            FOR UPDATE
            """,
            ([item.assignment_id for item in impacts],),
        ).fetchall()
        active = {cast(UUID, row["assignment_id"]): cast(UUID, row["company_id"]) for row in rows}
        for impact in impacts:
            if active.get(impact.assignment_id) != impact.from_company_id:
                raise PreviewConflict("an affected assignment changed after request")

    @staticmethod
    def _insert_decision(
        connection: Connection[Row],
        operation: Row,
        actor_id: str,
        decided_at: datetime,
        *,
        source_record_id: UUID | None,
        candidate_company_id: UUID | None,
    ) -> UUID:
        if source_record_id is None:
            source_row = connection.execute(
                "SELECT source_record_id FROM source_company_assignment "
                "ORDER BY recorded_at, assignment_id LIMIT 1"
            ).fetchone()
            if source_row is None:
                raise InvariantViolation("stewardship decision requires a source record")
            source_record_id = cast(UUID, source_row["source_record_id"])
        decision_id = uuid4()
        connection.execute(
            """
            INSERT INTO match_decision (
                decision_id, source_record_id, candidate_company_id, decision,
                confidence_band, decision_origin, ruleset_version, threshold_version,
                normalization_version, actor_id, reason_code, created_at
            ) VALUES (%s, %s, %s, %s, 'steward', 'steward', 'stewardship-v1',
                      'stewardship-v1', 'stewardship-v1', %s, %s, %s)
            """,
            (
                decision_id,
                source_record_id,
                candidate_company_id,
                cast(str, operation["operation_type"]),
                actor_id,
                cast(str, operation["reason_code"]),
                decided_at,
            ),
        )
        return decision_id

    @staticmethod
    def _close_assignment(
        connection: Connection[Row], assignment_id: UUID, effective_at: datetime
    ) -> None:
        updated = connection.execute(
            """
            UPDATE source_company_assignment
            SET assignment_status = 'superseded',
                valid_during = tstzrange(lower(valid_during), %s, '[)')
            WHERE assignment_id = %s AND assignment_status = 'active'
              AND lower(valid_during) < %s
            """,
            (effective_at, assignment_id, effective_at),
        ).rowcount
        if updated != 1:
            raise PreviewConflict("affected assignment is stale or has an invalid effective time")

    @staticmethod
    def _insert_assignment(
        connection: Connection[Row],
        *,
        source_record_id: UUID,
        company_id: UUID,
        decision_id: UUID,
        entity_version: int,
        effective_at: datetime,
    ) -> None:
        connection.execute(
            """
            INSERT INTO source_company_assignment (
                source_record_id, company_id, decision_id, assignment_status,
                valid_during, entity_version, recorded_at
            ) VALUES (%s, %s, %s, 'active', tstzrange(%s, NULL, '[)'), %s, %s)
            """,
            (
                source_record_id,
                company_id,
                decision_id,
                effective_at,
                entity_version,
                effective_at,
            ),
        )

    @staticmethod
    def _create_split_company(
        connection: Connection[Row],
        company_id: UUID,
        profile: CompanyProfile,
        *,
        source_operation_id: UUID,
        source_decision_id: UUID,
        source_record_id: UUID,
        effective_at: datetime,
    ) -> None:
        profile_payload = PostgresStewardshipRepository._profile_payload(profile)
        profile_hash = sha256(
            json.dumps(profile_payload, sort_keys=True, separators=(",", ":")).encode()
        ).digest()
        connection.execute(
            """
            INSERT INTO canonical_company_version (
                company_id, entity_version, preferred_legal_name, jurisdiction_code,
                legal_form_code, lifecycle_status, survivorship_ruleset_version,
                source_operation_id, source_decision_id, effective_at, recorded_at,
                profile_hash
            ) VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                company_id,
                profile.preferred_legal_name,
                profile.jurisdiction_code,
                profile.legal_form_code,
                profile.lifecycle_status,
                profile.survivorship_ruleset_version,
                source_operation_id,
                source_decision_id,
                effective_at,
                effective_at,
                profile_hash,
            ),
        )
        connection.execute(
            """
            INSERT INTO company_name (
                company_id, name_type, raw_name, normalized_name, normalization_version,
                is_preferred, source_record_id, valid_from, introducing_entity_version
            ) VALUES (%s, 'legal', %s, %s, 'stewardship-v1', true, %s, %s, 1)
            """,
            (
                company_id,
                profile.preferred_legal_name,
                profile.preferred_legal_name.casefold(),
                source_record_id,
                effective_at,
            ),
        )
        for identifier in profile.identifiers:
            connection.execute(
                """
                INSERT INTO company_identifier (
                    company_id, identifier_type, authority, jurisdiction_code, raw_value,
                    normalized_value, verification_status, is_authoritative,
                    source_record_id, valid_from, introducing_entity_version
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1)
                """,
                (
                    company_id,
                    identifier.identifier_type,
                    identifier.authority,
                    identifier.jurisdiction_code,
                    identifier.raw_value,
                    identifier.normalized_value,
                    identifier.verification_status.value,
                    identifier.is_authoritative,
                    source_record_id,
                    effective_at,
                ),
            )

    @staticmethod
    def _restore_company(
        connection: Connection[Row],
        company_id: UUID,
        *,
        source_operation_id: UUID,
        source_decision_id: UUID,
        effective_at: datetime,
    ) -> int:
        row = connection.execute(
            "SELECT current_entity_version FROM canonical_company WHERE company_id = %s",
            (company_id,),
        ).fetchone()
        if row is None:
            raise CompanyNotFound(str(company_id))
        old_version = cast(int, row["current_entity_version"])
        if old_version < 2:
            raise InvariantViolation("redirected company has no pre-merge version")
        new_version = old_version + 1
        connection.execute(
            """
            UPDATE canonical_company
            SET current_entity_version = %s, updated_at = %s,
                retired_at = NULL, merged_into_company_id = NULL
            WHERE company_id = %s
            """,
            (new_version, effective_at, company_id),
        )
        inserted = connection.execute(
            """
            INSERT INTO canonical_company_version (
                company_id, entity_version, preferred_legal_name, jurisdiction_code,
                legal_form_code, lifecycle_status, incorporated_on, dissolved_on,
                survivorship_ruleset_version, source_operation_id, source_decision_id,
                effective_at, recorded_at, profile_hash
            )
            SELECT company_id, %s, preferred_legal_name, jurisdiction_code,
                   legal_form_code, lifecycle_status, incorporated_on, dissolved_on,
                   survivorship_ruleset_version, %s, %s, %s, %s, profile_hash
            FROM canonical_company_version
            WHERE company_id = %s AND entity_version = %s
            """,
            (
                new_version,
                source_operation_id,
                source_decision_id,
                effective_at,
                effective_at,
                company_id,
                old_version - 1,
            ),
        ).rowcount
        if inserted != 1:
            raise InvariantViolation("redirected company pre-merge version is missing")
        return new_version

    @staticmethod
    def _bump_company(
        connection: Connection[Row],
        company_id: UUID,
        *,
        source_operation_id: UUID,
        source_decision_id: UUID,
        effective_at: datetime,
        lifecycle_status: str | None = None,
        retired_at: datetime | None = None,
        merged_into_company_id: UUID | None = None,
    ) -> int:
        row = connection.execute(
            "SELECT current_entity_version FROM canonical_company WHERE company_id = %s",
            (company_id,),
        ).fetchone()
        if row is None:
            raise CompanyNotFound(str(company_id))
        old_version = cast(int, row["current_entity_version"])
        new_version = old_version + 1
        connection.execute(
            """
            UPDATE canonical_company
            SET current_entity_version = %s, updated_at = %s,
                retired_at = COALESCE(%s, retired_at),
                merged_into_company_id = COALESCE(%s, merged_into_company_id)
            WHERE company_id = %s
            """,
            (new_version, effective_at, retired_at, merged_into_company_id, company_id),
        )
        connection.execute(
            """
            INSERT INTO canonical_company_version (
                company_id, entity_version, preferred_legal_name, jurisdiction_code,
                legal_form_code, lifecycle_status, incorporated_on, dissolved_on,
                survivorship_ruleset_version, source_operation_id, source_decision_id,
                effective_at, recorded_at, profile_hash
            )
            SELECT company_id, %s, preferred_legal_name, jurisdiction_code,
                   legal_form_code, COALESCE(%s, lifecycle_status), incorporated_on,
                   dissolved_on, survivorship_ruleset_version, %s, %s, %s, %s,
                   profile_hash
            FROM canonical_company_version
            WHERE company_id = %s AND entity_version = %s
            """,
            (
                new_version,
                lifecycle_status,
                source_operation_id,
                source_decision_id,
                effective_at,
                effective_at,
                company_id,
                old_version,
            ),
        )
        return new_version

    @staticmethod
    def _insert_event(
        connection: Connection[Row],
        company_id: UUID,
        entity_version: int,
        event_type: str,
        operation_id: UUID,
        occurred_at: datetime,
    ) -> UUID:
        event_id = uuid4()
        connection.execute(
            """
            INSERT INTO outbox_event (
                event_id, aggregate_type, aggregate_id, aggregate_version, event_type,
                payload, occurred_at, available_at
            ) VALUES (%s, 'canonical_company', %s, %s, %s, %s, %s, %s)
            """,
            (
                event_id,
                company_id,
                entity_version,
                event_type,
                Jsonb(
                    {
                        "company_id": str(company_id),
                        "entity_version": entity_version,
                        "operation_id": str(operation_id),
                    }
                ),
                occurred_at,
                occurred_at,
            ),
        )
        return event_id

    @staticmethod
    def _result(row: Row, *, replayed: bool) -> StewardshipResult:
        raw_result = row["result"]
        if not isinstance(raw_result, dict):
            raise InvariantViolation("applied stewardship operation has no result")
        result = cast(Mapping[str, Any], raw_result)
        return StewardshipResult(
            operation_id=cast(UUID, row["operation_id"]),
            operation_type=OperationType(cast(str, row["operation_type"])),
            status=OperationStatus(cast(str, row["status"])),
            affected_company_ids=tuple(
                UUID(str(item)) for item in cast(list[object], result["affected_company_ids"])
            ),
            outbox_event_ids=tuple(
                UUID(str(item)) for item in cast(list[object], result["outbox_event_ids"])
            ),
            replayed=replayed,
        )
