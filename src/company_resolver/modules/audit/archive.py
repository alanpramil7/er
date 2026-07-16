from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Protocol
from uuid import UUID

import orjson

from company_resolver.modules.events import EventEnvelope, TransportReceipt
from company_resolver.modules.events.transport import EventProducer


@dataclass(frozen=True, slots=True)
class AuditArchiveRecord:
    audit_event_id: UUID
    event_type: str
    actor_id: str
    purpose_code: str | None
    case_id: str | None
    trace_id: str
    protected_event: Mapping[str, object]
    occurred_at: datetime
    claim_token: UUID
    delivery_attempt: int


@dataclass(frozen=True, slots=True)
class AuditObject:
    uri: str
    version_id: str | None
    key: str


class AuditArchiveStore(Protocol):
    def claim_batch(self, *, limit: int) -> tuple[AuditArchiveRecord, ...]: ...

    def mark_archived(
        self,
        record: AuditArchiveRecord,
        *,
        archived: AuditObject,
        receipt: TransportReceipt,
        content_hash: bytes,
        archived_at: datetime,
    ) -> bool: ...

    def mark_failed(
        self, record: AuditArchiveRecord, *, error: str, failed_at: datetime
    ) -> bool: ...


class AuditObjectArchive(Protocol):
    def put(self, record: AuditArchiveRecord, content: bytes) -> AuditObject: ...


@dataclass(frozen=True, slots=True)
class AuditArchiveBatchResult:
    claimed: int
    archived: int
    failed: int
    stale: int


def _utc_now() -> datetime:
    return datetime.now(UTC)


class AuditArchiveWorker:
    def __init__(
        self,
        *,
        store: AuditArchiveStore,
        archive: AuditObjectArchive,
        producer: EventProducer,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._store = store
        self._archive = archive
        self._producer = producer
        self._clock = clock

    async def archive_batch(self, *, limit: int = 100) -> AuditArchiveBatchResult:
        if limit < 1 or limit > 1000:
            raise ValueError("audit archive batch limit must be between 1 and 1000")
        records = self._store.claim_batch(limit=limit)
        archived_count = 0
        failed = 0
        stale = 0
        for record in records:
            content = self._serialize(record)
            content_hash = sha256(content).digest()
            try:
                archived = self._archive.put(record, content)
                receipt = await self._producer.publish(
                    EventEnvelope(
                        event_id=record.audit_event_id,
                        aggregate_type="audit_event",
                        aggregate_id=record.audit_event_id,
                        aggregate_version=1,
                        event_type="audit.archived.v1",
                        occurred_at=record.occurred_at,
                        body=content,
                    )
                )
            except Exception as error:
                message = str(error) or type(error).__name__
                if self._store.mark_failed(record, error=message, failed_at=self._clock()):
                    failed += 1
                else:
                    stale += 1
                continue
            if self._store.mark_archived(
                record,
                archived=archived,
                receipt=receipt,
                content_hash=content_hash,
                archived_at=self._clock(),
            ):
                archived_count += 1
            else:
                stale += 1
        return AuditArchiveBatchResult(
            claimed=len(records), archived=archived_count, failed=failed, stale=stale
        )

    @staticmethod
    def _serialize(record: AuditArchiveRecord) -> bytes:
        return orjson.dumps(
            {
                "actor_id": record.actor_id,
                "audit_event_id": str(record.audit_event_id),
                "case_id": record.case_id,
                "event_type": record.event_type,
                "occurred_at": record.occurred_at.isoformat(),
                "protected_event": record.protected_event,
                "purpose_code": record.purpose_code,
                "schema_version": "audit-archive-v1",
                "trace_id": record.trace_id,
            },
            option=orjson.OPT_SORT_KEYS,
        )
