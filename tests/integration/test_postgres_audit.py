from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest

from company_resolver.adapters.postgres.audit import PostgresAuditModule
from company_resolver.modules.audit import AuditEvent

pytestmark = pytest.mark.integration


def test_records_protected_audit_event_in_durable_outbox(database_url: str) -> None:
    module = PostgresAuditModule(database_url)
    audit_event_id = uuid4()
    receipt = module.record(
        AuditEvent(
            audit_event_id=audit_event_id,
            event_type="company.search",
            actor_id="analyst-1",
            purpose_code="CUSTOMER_SERVICE",
            case_id=None,
            trace_id="trace-1",
            protected_event={
                "query_hash": "a" * 64,
                "mandatory_filters": {"residency": ["UK"]},
                "returned_company_ids": [],
                "response_count": 0,
                "status": "ok",
            },
            occurred_at=datetime.now(UTC),
        )
    )

    assert receipt.audit_event_id == audit_event_id
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT protected_event, archived_at FROM audit_outbox WHERE audit_event_id = %s",
            (audit_event_id,),
        ).fetchone()
    assert row is not None
    assert row[0]["query_hash"] == "a" * 64
    assert row[1] is None
