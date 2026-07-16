from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import dict_row

from company_resolver.modules.audit.archive import AuditArchiveRecord, AuditObject
from company_resolver.modules.events import TransportReceipt

Row = dict[str, Any]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class PostgresAuditArchiveStore:
    def __init__(
        self,
        database_url: str,
        *,
        lease_duration: timedelta = timedelta(minutes=1),
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._database_url = database_url
        self._lease_duration = lease_duration
        self._clock = clock

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def claim_batch(self, *, limit: int) -> tuple[AuditArchiveRecord, ...]:
        if limit < 1 or limit > 1000:
            raise ValueError("audit archive claim limit must be between 1 and 1000")
        now = self._clock()
        expired_before = now - self._lease_duration
        claimed: list[AuditArchiveRecord] = []
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT audit_event_id
                FROM audit_outbox
                WHERE archived_at IS NULL
                  AND (claimed_at IS NULL OR claimed_at <= %s)
                ORDER BY occurred_at, audit_event_id
                FOR UPDATE SKIP LOCKED
                LIMIT %s
                """,
                (expired_before, limit),
            ).fetchall()
            for row in rows:
                claim_token = uuid4()
                claimed_row = connection.execute(
                    """
                    UPDATE audit_outbox
                    SET claim_token = %s, claimed_at = %s,
                        attempt_count = attempt_count + 1, last_error = NULL
                    WHERE audit_event_id = %s AND archived_at IS NULL
                    RETURNING audit_event_id, event_type, actor_id, purpose_code, case_id,
                              trace_id, protected_event, occurred_at, attempt_count
                    """,
                    (claim_token, now, row["audit_event_id"]),
                ).fetchone()
                if claimed_row is None:
                    continue
                claimed.append(
                    AuditArchiveRecord(
                        audit_event_id=cast(UUID, claimed_row["audit_event_id"]),
                        event_type=cast(str, claimed_row["event_type"]),
                        actor_id=cast(str, claimed_row["actor_id"]),
                        purpose_code=cast(str | None, claimed_row["purpose_code"]),
                        case_id=cast(str | None, claimed_row["case_id"]),
                        trace_id=cast(str, claimed_row["trace_id"]),
                        protected_event=cast(dict[str, object], claimed_row["protected_event"]),
                        occurred_at=cast(datetime, claimed_row["occurred_at"]),
                        claim_token=claim_token,
                        delivery_attempt=cast(int, claimed_row["attempt_count"]),
                    )
                )
        return tuple(claimed)

    def mark_archived(
        self,
        record: AuditArchiveRecord,
        *,
        archived: AuditObject,
        receipt: TransportReceipt,
        content_hash: bytes,
        archived_at: datetime,
    ) -> bool:
        partition_key = record.occurred_at.date().isoformat()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE audit_outbox
                SET archived_at = %s, archive_object_uri = %s,
                    archive_object_version = %s, archive_content_hash = %s,
                    kafka_partition = %s, kafka_offset = %s,
                    claim_token = NULL, claimed_at = NULL, last_error = NULL
                WHERE audit_event_id = %s AND archived_at IS NULL AND claim_token = %s
                """,
                (
                    archived_at,
                    archived.uri,
                    archived.version_id,
                    content_hash,
                    receipt.partition,
                    receipt.offset,
                    record.audit_event_id,
                    record.claim_token,
                ),
            )
            if cursor.rowcount != 1:
                return False
            connection.execute(
                """
                INSERT INTO audit_archive_checkpoint (
                    archive_name, partition_key, last_audit_event_id, last_occurred_at,
                    object_uri, object_version, content_hash, updated_at
                ) VALUES ('company-audit-v1', %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (archive_name, partition_key) DO UPDATE SET
                    last_audit_event_id = EXCLUDED.last_audit_event_id,
                    last_occurred_at = EXCLUDED.last_occurred_at,
                    object_uri = EXCLUDED.object_uri,
                    object_version = EXCLUDED.object_version,
                    content_hash = EXCLUDED.content_hash,
                    updated_at = EXCLUDED.updated_at
                WHERE audit_archive_checkpoint.last_occurred_at IS NULL
                   OR audit_archive_checkpoint.last_occurred_at <= EXCLUDED.last_occurred_at
                """,
                (
                    partition_key,
                    record.audit_event_id,
                    record.occurred_at,
                    archived.uri,
                    archived.version_id,
                    content_hash,
                    archived_at,
                ),
            )
        return True

    def mark_failed(
        self, record: AuditArchiveRecord, *, error: str, failed_at: datetime
    ) -> bool:
        del failed_at
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE audit_outbox
                SET claim_token = NULL, claimed_at = NULL, last_error = %s
                WHERE audit_event_id = %s AND archived_at IS NULL AND claim_token = %s
                """,
                (error, record.audit_event_id, record.claim_token),
            )
        return cursor.rowcount == 1
