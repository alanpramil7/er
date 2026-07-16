import json
from collections.abc import Mapping
from datetime import datetime
from hashlib import sha256
from typing import Any, cast
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.errors import CheckViolation, ExclusionViolation, IntegrityError, UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from company_resolver.domain.errors import (
    ApprovalConflict,
    CompanyNotFound,
    ExpectedVersionConflict,
    IdempotencyConflict,
    InvariantViolation,
    SourceRecordNotFound,
)
from company_resolver.domain.model import (
    CommitResult,
    CompanyIdentifier,
    CompanyProfile,
    CompanySnapshot,
    DecisionKind,
    Idempotency,
    IdentifierVerification,
    OutboxEvent,
    ResolutionPlan,
    SourceRecord,
    StewardshipApproval,
    StewardshipOperationRequest,
)

Row = dict[str, Any]


class PostgresCanonicalStore:
    """PostgreSQL transaction boundary for the first canonical identity slice."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def record_source(self, record: SourceRecord, idempotency: Idempotency) -> SourceRecord:
        try:
            with self._connect() as connection:
                existing = connection.execute(
                    "SELECT request_hash, source_record_id FROM ingestion_idempotency "
                    "WHERE idempotency_scope = %s AND idempotency_key = %s FOR UPDATE",
                    (idempotency.actor_id, idempotency.key),
                ).fetchone()
                if existing is not None:
                    if bytes(existing["request_hash"]) != idempotency.request_hash:
                        raise IdempotencyConflict(
                            "idempotency key was reused for a different request"
                        )
                    return self._load_source(connection, cast(UUID, existing["source_record_id"]))

                source_exists = connection.execute(
                    "SELECT 1 FROM source_record WHERE source_record_id = %s FOR UPDATE",
                    (record.source_record_id,),
                ).fetchone()
                if source_exists is not None:
                    stored_record = self._load_source(connection, record.source_record_id)
                    if stored_record != record:
                        raise InvariantViolation(
                            "source identity already exists with different immutable evidence"
                        )
                    connection.execute(
                        """
                        INSERT INTO ingestion_idempotency (
                            idempotency_scope, idempotency_key, request_hash,
                            source_record_id, result, created_at
                        ) VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (
                            idempotency.actor_id,
                            idempotency.key,
                            idempotency.request_hash,
                            record.source_record_id,
                            Jsonb({"source_record_id": str(record.source_record_id)}),
                            record.ingested_at,
                        ),
                    )
                    return stored_record

                connection.execute(
                    """
                    INSERT INTO source_record (
                        source_record_id, source_system, source_native_key, source_version,
                        schema_version, extraction_version, payload_hash, raw_object_uri,
                        raw_object_etag, source_event_time, ingested_at, data_owner,
                        residency_partition, security_classification
                    ) VALUES (
                        %(source_record_id)s, %(source_system)s, %(source_native_key)s,
                        %(source_version)s, %(schema_version)s, %(extraction_version)s,
                        %(payload_hash)s, %(raw_object_uri)s, %(raw_object_etag)s,
                        %(source_event_time)s, %(ingested_at)s, %(data_owner)s,
                        %(residency_partition)s, %(security_classification)s
                    )
                    """,
                    {
                        "source_record_id": record.source_record_id,
                        "source_system": record.source_system,
                        "source_native_key": record.source_native_key,
                        "source_version": record.source_version,
                        "schema_version": record.schema_version,
                        "extraction_version": record.extraction_version,
                        "payload_hash": record.payload_hash,
                        "raw_object_uri": record.raw_object_uri,
                        "raw_object_etag": record.raw_object_etag,
                        "source_event_time": record.source_event_time,
                        "ingested_at": record.ingested_at,
                        "data_owner": record.data_owner,
                        "residency_partition": record.residency_partition,
                        "security_classification": record.security_classification,
                    },
                )
                connection.execute(
                    "INSERT INTO source_record_processing "
                    "(source_record_id, processing_status, updated_at) VALUES (%s, 'recorded', %s)",
                    (record.source_record_id, record.ingested_at),
                )
                event_id = uuid4()
                payload = {
                    "source_record_id": str(record.source_record_id),
                    "source_system": record.source_system,
                    "source_native_key": record.source_native_key,
                    "source_version": record.source_version,
                }
                connection.execute(
                    """
                    INSERT INTO outbox_event (
                        event_id, aggregate_type, aggregate_id, aggregate_version, event_type,
                        payload, occurred_at, available_at
                    ) VALUES (%s, 'source_record', %s, 0, 'source.recorded.v1', %s, %s, %s)
                    """,
                    (
                        event_id,
                        record.source_record_id,
                        Jsonb(payload),
                        record.ingested_at,
                        record.ingested_at,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO ingestion_idempotency (
                        idempotency_scope, idempotency_key, request_hash, source_record_id,
                        result, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        idempotency.actor_id,
                        idempotency.key,
                        idempotency.request_hash,
                        record.source_record_id,
                        Jsonb({"source_record_id": str(record.source_record_id)}),
                        record.ingested_at,
                    ),
                )
                return record
        except (IdempotencyConflict, SourceRecordNotFound):
            raise
        except IntegrityError as error:
            raise InvariantViolation("source record invariant rejected the write") from error

    def commit(self, plan: ResolutionPlan, idempotency: Idempotency) -> CommitResult:
        try:
            with self._connect() as connection:
                replay = self._load_commit_replay(connection, idempotency)
                if replay is not None:
                    return replay
                self._require_source(connection, plan.source_record_id)

                if plan.decision is DecisionKind.CREATE:
                    result = self._create_company(connection, plan)
                elif plan.decision is DecisionKind.ASSIGN:
                    result = self._assign_company(connection, plan)
                else:
                    raise InvariantViolation(
                        f"the canonical store cannot commit a {plan.decision.value} plan"
                    )

                connection.execute(
                    """
                    INSERT INTO canonical_commit_idempotency (
                        actor_id, idempotency_key, request_hash, company_id, decision_id,
                        outbox_event_id, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        idempotency.actor_id,
                        idempotency.key,
                        idempotency.request_hash,
                        result.company.company_id,
                        result.decision_id,
                        result.outbox_event_id,
                        plan.decided_at,
                    ),
                )
                return result
        except (ExpectedVersionConflict, IdempotencyConflict, SourceRecordNotFound):
            raise
        except UniqueViolation as error:
            constraint = error.diag.constraint_name
            if constraint == "company_identifier_active_authoritative_unique_idx":
                raise InvariantViolation(
                    "verified authoritative identifier already belongs to another company"
                ) from error
            raise InvariantViolation(f"unique identity invariant failed: {constraint}") from error
        except ExclusionViolation as error:
            if error.diag.table_name == "source_company_assignment":
                raise InvariantViolation(
                    "source record would have an overlapping active assignment"
                ) from error
            raise InvariantViolation("temporal identity invariant rejected the change") from error
        except IntegrityError as error:
            raise InvariantViolation("canonical identity invariant rejected the change") from error

    def snapshot(self, company_id: UUID) -> CompanySnapshot:
        with self._connect() as connection:
            return self._snapshot(connection, company_id)

    def unpublished_events(self, *, limit: int = 100) -> tuple[OutboxEvent, ...]:
        if limit < 1 or limit > 1000:
            raise ValueError("outbox limit must be between 1 and 1000")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT event_id, aggregate_id, aggregate_version, event_type, payload, occurred_at
                FROM outbox_event
                WHERE published_at IS NULL AND available_at <= now()
                ORDER BY occurred_at, event_id
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        return tuple(
            OutboxEvent(
                event_id=cast(UUID, row["event_id"]),
                aggregate_id=cast(UUID, row["aggregate_id"]),
                aggregate_version=cast(int, row["aggregate_version"]),
                event_type=cast(str, row["event_type"]),
                payload=json.dumps(row["payload"], sort_keys=True, separators=(",", ":")).encode(),
                occurred_at=cast(datetime, row["occurred_at"]),
            )
            for row in rows
        )

    def request_operation(self, request: StewardshipOperationRequest) -> None:
        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO entity_operation (
                        operation_id, operation_type, status, requester_actor_id,
                        dual_control_required, idempotency_key, request_hash, reason_code,
                        justification, preview_hash, preview_expires_at, requested_at
                    ) VALUES (%s, %s, 'requested', %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        request.operation_id,
                        request.operation_type,
                        request.requester_actor_id,
                        request.dual_control_required,
                        request.idempotency_key,
                        request.request_hash,
                        request.reason_code,
                        request.justification,
                        request.preview_hash,
                        request.preview_expires_at,
                        request.requested_at,
                    ),
                )
        except UniqueViolation as error:
            raise IdempotencyConflict(
                "stewardship idempotency key was reused for a different operation"
            ) from error
        except IntegrityError as error:
            raise InvariantViolation(
                "stewardship operation invariant rejected the request"
            ) from error

    def approve_operation(self, approval: StewardshipApproval) -> None:
        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO entity_operation_approval (
                        operation_id, approver_actor_id, decision, reason, decided_at
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        approval.operation_id,
                        approval.approver_actor_id,
                        approval.decision,
                        approval.reason,
                        approval.decided_at,
                    ),
                )
        except CheckViolation as error:
            if error.diag.constraint_name == "entity_operation_distinct_approver":
                raise ApprovalConflict(
                    "requester cannot approve a dual-control operation"
                ) from error
            raise InvariantViolation("approval invariant rejected the decision") from error
        except IntegrityError as error:
            raise InvariantViolation("approval invariant rejected the decision") from error

    def _load_source(self, connection: Connection[Row], source_record_id: UUID) -> SourceRecord:
        row = connection.execute(
            "SELECT * FROM source_record WHERE source_record_id = %s", (source_record_id,)
        ).fetchone()
        if row is None:
            raise SourceRecordNotFound(str(source_record_id))
        return SourceRecord(
            source_record_id=cast(UUID, row["source_record_id"]),
            source_system=cast(str, row["source_system"]),
            source_native_key=cast(str, row["source_native_key"]),
            source_version=cast(str, row["source_version"]),
            schema_version=cast(str, row["schema_version"]),
            extraction_version=cast(str, row["extraction_version"]),
            payload_hash=bytes(row["payload_hash"]),
            raw_object_uri=cast(str, row["raw_object_uri"]),
            raw_object_etag=cast(str | None, row["raw_object_etag"]),
            source_event_time=cast(datetime | None, row["source_event_time"]),
            ingested_at=cast(datetime, row["ingested_at"]),
            data_owner=cast(str, row["data_owner"]),
            residency_partition=cast(str, row["residency_partition"]),
            security_classification=cast(str, row["security_classification"]),
        )

    def _require_source(self, connection: Connection[Row], source_record_id: UUID) -> None:
        exists = connection.execute(
            "SELECT 1 FROM source_record WHERE source_record_id = %s", (source_record_id,)
        ).fetchone()
        if exists is None:
            raise SourceRecordNotFound(str(source_record_id))

    def _load_commit_replay(
        self, connection: Connection[Row], idempotency: Idempotency
    ) -> CommitResult | None:
        row = connection.execute(
            """
            SELECT request_hash, company_id, decision_id, outbox_event_id
            FROM canonical_commit_idempotency
            WHERE actor_id = %s AND idempotency_key = %s
            FOR UPDATE
            """,
            (idempotency.actor_id, idempotency.key),
        ).fetchone()
        if row is None:
            return None
        if bytes(row["request_hash"]) != idempotency.request_hash:
            raise IdempotencyConflict("idempotency key was reused for a different request")
        return CommitResult(
            company=self._snapshot(connection, cast(UUID, row["company_id"])),
            decision_id=cast(UUID, row["decision_id"]),
            outbox_event_id=cast(UUID, row["outbox_event_id"]),
            replayed=True,
        )

    def _create_company(self, connection: Connection[Row], plan: ResolutionPlan) -> CommitResult:
        if plan.profile is None:
            raise InvariantViolation("create plan has no company profile")
        company_id = uuid4()
        decision_id = uuid4()
        outbox_event_id = uuid4()
        profile_hash = self._profile_hash(plan.profile)

        connection.execute(
            """
            INSERT INTO canonical_company (
                company_id, current_entity_version, created_at, updated_at,
                residency_partition, security_classification
            ) VALUES (%s, 1, %s, %s, %s, %s)
            """,
            (
                company_id,
                plan.decided_at,
                plan.decided_at,
                plan.profile.residency_partition,
                plan.profile.security_classification,
            ),
        )
        self._insert_decision(connection, decision_id, plan, company_id=None)
        connection.execute(
            """
            INSERT INTO canonical_company_version (
                company_id, entity_version, preferred_legal_name, jurisdiction_code,
                legal_form_code, lifecycle_status, survivorship_ruleset_version,
                source_decision_id, effective_at, recorded_at, profile_hash
            ) VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                company_id,
                plan.profile.preferred_legal_name,
                plan.profile.jurisdiction_code,
                plan.profile.legal_form_code,
                plan.profile.lifecycle_status,
                plan.profile.survivorship_ruleset_version,
                decision_id,
                plan.decided_at,
                plan.decided_at,
                profile_hash,
            ),
        )
        connection.execute(
            """
            INSERT INTO company_name (
                company_id, name_type, raw_name, normalized_name, normalization_version,
                is_preferred, source_record_id, valid_from, introducing_entity_version
            ) VALUES (%s, 'legal', %s, %s, %s, true, %s, %s, 1)
            """,
            (
                company_id,
                plan.profile.preferred_legal_name,
                plan.profile.preferred_legal_name.casefold(),
                plan.normalization_version,
                plan.source_record_id,
                plan.decided_at,
            ),
        )
        for identifier in plan.profile.identifiers:
            self._insert_identifier(
                connection, company_id, plan.source_record_id, plan.decided_at, identifier
            )
        self._insert_assignment(connection, plan, company_id, decision_id, entity_version=1)
        self._insert_evidence(connection, decision_id, plan)
        self._insert_company_event(
            connection,
            outbox_event_id,
            company_id,
            entity_version=1,
            event_type="canonical.company.created.v1",
            source_record_id=plan.source_record_id,
            occurred_at=plan.decided_at,
        )
        return CommitResult(
            company=self._snapshot(connection, company_id),
            decision_id=decision_id,
            outbox_event_id=outbox_event_id,
        )

    def _assign_company(self, connection: Connection[Row], plan: ResolutionPlan) -> CommitResult:
        company_id = plan.candidate_company_id
        expected_version = plan.expected_company_version
        if company_id is None or expected_version is None:
            raise InvariantViolation("assign plan is missing its company version")
        company_row = connection.execute(
            "SELECT current_entity_version FROM canonical_company "
            "WHERE company_id = %s AND retired_at IS NULL FOR UPDATE",
            (company_id,),
        ).fetchone()
        if company_row is None:
            raise CompanyNotFound(str(company_id))
        actual_version = cast(int, company_row["current_entity_version"])
        if actual_version != expected_version:
            raise ExpectedVersionConflict(
                f"expected version {expected_version}, found {actual_version}"
            )

        new_version = actual_version + 1
        decision_id = uuid4()
        outbox_event_id = uuid4()
        self._insert_decision(connection, decision_id, plan, company_id=company_id)
        self._insert_evidence(connection, decision_id, plan)
        self._insert_assignment(
            connection, plan, company_id, decision_id, entity_version=new_version
        )
        connection.execute(
            "UPDATE canonical_company SET current_entity_version = %s, updated_at = %s "
            "WHERE company_id = %s",
            (new_version, plan.decided_at, company_id),
        )
        connection.execute(
            """
            INSERT INTO canonical_company_version (
                company_id, entity_version, preferred_legal_name, jurisdiction_code,
                legal_form_code, lifecycle_status, incorporated_on, dissolved_on,
                survivorship_ruleset_version, source_decision_id, effective_at,
                recorded_at, profile_hash
            )
            SELECT company_id, %s, preferred_legal_name, jurisdiction_code,
                   legal_form_code, lifecycle_status, incorporated_on, dissolved_on,
                   survivorship_ruleset_version, %s, %s, %s, profile_hash
            FROM canonical_company_version
            WHERE company_id = %s AND entity_version = %s
            """,
            (
                new_version,
                decision_id,
                plan.decided_at,
                plan.decided_at,
                company_id,
                actual_version,
            ),
        )
        self._insert_company_event(
            connection,
            outbox_event_id,
            company_id,
            entity_version=new_version,
            event_type="canonical.assignment.created.v1",
            source_record_id=plan.source_record_id,
            occurred_at=plan.decided_at,
        )
        return CommitResult(
            company=self._snapshot(connection, company_id),
            decision_id=decision_id,
            outbox_event_id=outbox_event_id,
        )

    def _insert_decision(
        self,
        connection: Connection[Row],
        decision_id: UUID,
        plan: ResolutionPlan,
        company_id: UUID | None,
    ) -> None:
        confidence_band = "exact" if plan.decision is DecisionKind.ASSIGN else "new"
        connection.execute(
            """
            INSERT INTO match_decision (
                decision_id, source_record_id, candidate_company_id, decision,
                confidence_band, decision_origin, ruleset_version, threshold_version,
                normalization_version, reason_code, created_at
            ) VALUES (%s, %s, %s, %s, %s, 'automatic', %s, 'thresholds-v1', %s, %s, %s)
            """,
            (
                decision_id,
                plan.source_record_id,
                company_id,
                plan.decision.value,
                confidence_band,
                plan.ruleset_version,
                plan.normalization_version,
                plan.reason_code,
                plan.decided_at,
            ),
        )

    def _insert_evidence(
        self, connection: Connection[Row], decision_id: UUID, plan: ResolutionPlan
    ) -> None:
        for evidence in plan.evidence:
            connection.execute(
                """
                INSERT INTO match_feature_evidence (
                    decision_id, feature_name, evidence_kind, source_value_hash,
                    candidate_value_hash, comparison_level, feature_value, match_weight,
                    explanation, ruleset_version
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    decision_id,
                    evidence.feature_name,
                    evidence.kind.value,
                    evidence.source_value_hash,
                    evidence.candidate_value_hash,
                    evidence.comparison,
                    evidence.feature_value,
                    evidence.match_weight,
                    evidence.explanation,
                    evidence.ruleset_version,
                ),
            )

    def _insert_assignment(
        self,
        connection: Connection[Row],
        plan: ResolutionPlan,
        company_id: UUID,
        decision_id: UUID,
        entity_version: int,
    ) -> None:
        connection.execute(
            """
            INSERT INTO source_company_assignment (
                source_record_id, company_id, decision_id, assignment_status,
                valid_during, entity_version, recorded_at
            ) VALUES (%s, %s, %s, 'active', tstzrange(%s, NULL, '[)'), %s, %s)
            """,
            (
                plan.source_record_id,
                company_id,
                decision_id,
                plan.decided_at,
                entity_version,
                plan.decided_at,
            ),
        )

    def _insert_identifier(
        self,
        connection: Connection[Row],
        company_id: UUID,
        source_record_id: UUID,
        valid_from: datetime,
        identifier: CompanyIdentifier,
    ) -> None:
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
                valid_from,
            ),
        )

    def _insert_company_event(
        self,
        connection: Connection[Row],
        event_id: UUID,
        company_id: UUID,
        *,
        entity_version: int,
        event_type: str,
        source_record_id: UUID,
        occurred_at: datetime,
    ) -> None:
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
                        "source_record_id": str(source_record_id),
                    }
                ),
                occurred_at,
                occurred_at,
            ),
        )

    def _snapshot(self, connection: Connection[Row], company_id: UUID) -> CompanySnapshot:
        row = connection.execute(
            """
            SELECT c.company_id, c.current_entity_version, c.created_at, c.updated_at,
                   c.retired_at, c.merged_into_company_id,
                   v.preferred_legal_name, v.jurisdiction_code, v.legal_form_code,
                   v.lifecycle_status, v.survivorship_ruleset_version,
                   c.residency_partition, c.security_classification
            FROM canonical_company c
            JOIN canonical_company_version v
              ON v.company_id = c.company_id
             AND v.entity_version = c.current_entity_version
            WHERE c.company_id = %s
            """,
            (company_id,),
        ).fetchone()
        if row is None:
            raise CompanyNotFound(str(company_id))
        identifier_rows = connection.execute(
            """
            SELECT identifier_type, authority, jurisdiction_code, raw_value,
                   normalized_value, verification_status, is_authoritative
            FROM company_identifier
            WHERE company_id = %s AND valid_to IS NULL
            ORDER BY identifier_type, normalized_value
            """,
            (company_id,),
        ).fetchall()
        assignment_rows = connection.execute(
            """
            SELECT source_record_id
            FROM source_company_assignment
            WHERE company_id = %s AND assignment_status = 'active'
              AND valid_during @> now()
            """,
            (company_id,),
        ).fetchall()
        identifiers = tuple(
            CompanyIdentifier(
                identifier_type=cast(str, item["identifier_type"]),
                authority=cast(str | None, item["authority"]),
                jurisdiction_code=cast(str | None, item["jurisdiction_code"]),
                raw_value=cast(str, item["raw_value"]),
                normalized_value=cast(str, item["normalized_value"]),
                verification_status=IdentifierVerification(cast(str, item["verification_status"])),
                is_authoritative=cast(bool, item["is_authoritative"]),
            )
            for item in identifier_rows
        )
        assigned_ids = tuple(
            sorted(
                (cast(UUID, item["source_record_id"]) for item in assignment_rows),
                key=str,
            )
        )
        return CompanySnapshot(
            company_id=cast(UUID, row["company_id"]),
            entity_version=cast(int, row["current_entity_version"]),
            profile=CompanyProfile(
                preferred_legal_name=cast(str, row["preferred_legal_name"]),
                jurisdiction_code=cast(str | None, row["jurisdiction_code"]),
                legal_form_code=cast(str | None, row["legal_form_code"]),
                lifecycle_status=cast(str, row["lifecycle_status"]),
                survivorship_ruleset_version=cast(str, row["survivorship_ruleset_version"]),
                residency_partition=cast(str, row["residency_partition"]),
                security_classification=cast(str, row["security_classification"]),
                identifiers=identifiers,
            ),
            assigned_source_record_ids=assigned_ids,
            created_at=cast(datetime, row["created_at"]),
            updated_at=cast(datetime, row["updated_at"]),
            retired_at=cast(datetime | None, row["retired_at"]),
            merged_into_company_id=cast(UUID | None, row["merged_into_company_id"]),
        )

    @staticmethod
    def _profile_hash(profile: CompanyProfile) -> bytes:
        document: Mapping[str, object] = {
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
                    "authority": item.authority,
                    "jurisdiction_code": item.jurisdiction_code,
                    "normalized_value": item.normalized_value,
                    "verification_status": item.verification_status.value,
                    "is_authoritative": item.is_authoritative,
                }
                for item in profile.identifiers
            ],
        }
        return sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).digest()
