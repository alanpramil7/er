# pyright: reportMissingParameterType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownParameterType=false
from datetime import UTC, datetime
from uuid import UUID

import pytest

from company_resolver.modules.audit.archive import (
    AuditArchiveRecord,
    AuditArchiveWorker,
    AuditObject,
)
from company_resolver.modules.events import TransportReceipt

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
EVENT_ID = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")


class Store:
    def __init__(self) -> None:
        self.record = AuditArchiveRecord(
            audit_event_id=EVENT_ID,
            event_type="company.search",
            actor_id="analyst-1",
            purpose_code="CUSTOMER_SERVICE",
            case_id=None,
            trace_id="trace-1",
            protected_event={"response_count": 1},
            occurred_at=NOW,
            claim_token=UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"),
            delivery_attempt=1,
        )
        self.complete = False

    def claim_batch(self, *, limit: int):
        del limit
        return () if self.complete else (self.record,)

    def mark_archived(self, record, *, archived, receipt, content_hash, archived_at):
        del record, archived, receipt, content_hash, archived_at
        self.complete = True
        return True

    def mark_failed(self, record, *, error, failed_at):
        del record, error, failed_at
        return True


class Archive:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.put_count = 0

    def put(self, record, content):
        key = f"v1/year=2026/month=01/day=02/{record.audit_event_id}.json"
        if key not in self.objects:
            self.objects[key] = content
            self.put_count += 1
        return AuditObject(
            uri=f"s3://company-audit/{key}",
            version_id="version-1",
            key=key,
        )


class Producer:
    def __init__(self) -> None:
        self.events = []

    async def publish(self, event):
        self.events.append(event)
        return TransportReceipt(topic="audit-events", partition=0, offset=1)


@pytest.mark.asyncio
async def test_archive_worker_writes_partitioned_object_and_replay_is_safe() -> None:
    store = Store()
    archive = Archive()
    producer = Producer()
    worker = AuditArchiveWorker(store=store, archive=archive, producer=producer, clock=lambda: NOW)

    first = await worker.archive_batch(limit=10)
    replay = await worker.archive_batch(limit=10)

    assert first.archived == 1
    assert replay.claimed == 0
    assert archive.put_count == 1
    assert len(producer.events) == 1
    assert producer.events[0].event_id == EVENT_ID
    assert producer.events[0].event_type == "audit.archived.v1"
    assert next(iter(archive.objects)).startswith("v1/year=2026/month=01/day=02/")
