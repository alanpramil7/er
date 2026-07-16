from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from company_resolver.modules.audit import AuditEvent, AuditReceipt

Row = dict[str, Any]


class PostgresAuditModule:
    """Durably enqueue protected audit events for asynchronous archival."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def record(self, event: AuditEvent) -> AuditReceipt:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO audit_outbox (
                    audit_event_id, event_type, actor_id, purpose_code, case_id,
                    trace_id, protected_event, occurred_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (audit_event_id) DO NOTHING
                """,
                (
                    event.audit_event_id,
                    event.event_type,
                    event.actor_id,
                    event.purpose_code,
                    event.case_id,
                    event.trace_id,
                    Jsonb(event.protected_event),
                    event.occurred_at,
                ),
            )
        return AuditReceipt(
            audit_event_id=event.audit_event_id,
            recorded_at=event.occurred_at,
        )
