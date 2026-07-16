from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from company_resolver.modules.events import (
    ConsumerCheckpoint,
    ConsumerCheckpointStore,
    ConsumerPosition,
    DeadLetterEvent,
    DeadLetterStore,
    EventConsumer,
    EventEnvelope,
    ProcessedEventLedger,
    ProcessedEventRecord,
)
from company_resolver.modules.projection.interfaces import CompanyProjectionApplication
from company_resolver.modules.projection.state import ProjectionDisposition


class ProjectionWriteIndex(Protocol):
    async def ensure_initial_index(self) -> str: ...

    async def put(
        self,
        physical_index: str,
        *,
        company_id: UUID,
        entity_version: int,
        document: Mapping[str, object],
        refresh: bool = True,
    ) -> None: ...


class ProjectionSourceNotReady(RuntimeError):
    pass


class UnsupportedProjectionEvent(ValueError):
    pass


class ProjectionEventDisposition(StrEnum):
    APPLIED = "applied"
    REPAIRED = "repaired"
    DUPLICATE_EVENT = "duplicate_event"
    DUPLICATE_STATE = "duplicate_state"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class ProjectionEventResult:
    event_id: UUID
    company_id: UUID
    disposition: ProjectionEventDisposition
    entity_version: int
    content_hash: bytes | None


class ProjectionEventProcessor:
    """Coalesces delivered canonical events into one guarded company projection write."""

    def __init__(
        self,
        *,
        projector: CompanyProjectionApplication,
        index: ProjectionWriteIndex,
        ledger: ProcessedEventLedger,
        consumer_name: str,
    ) -> None:
        if not consumer_name.strip():
            raise ValueError("projection consumer name is required")
        self._projector = projector
        self._index = index
        self._ledger = ledger
        self._consumer_name = consumer_name

    async def process(self, event: EventEnvelope) -> ProjectionEventResult:
        if event.aggregate_type != "canonical_company":
            raise UnsupportedProjectionEvent(
                f"aggregate type {event.aggregate_type!r} is not a company projection event"
            )
        if self._ledger.already_processed(
            consumer_name=self._consumer_name,
            event_id=event.event_id,
        ):
            return ProjectionEventResult(
                event_id=event.event_id,
                company_id=event.aggregate_id,
                disposition=ProjectionEventDisposition.DUPLICATE_EVENT,
                entity_version=event.aggregate_version,
                content_hash=None,
            )

        plan = self._projector.prepare(
            event.aggregate_id,
            observed_entity_version=event.aggregate_version,
            indexed_at=event.occurred_at,
        )
        if plan.disposition is ProjectionDisposition.SOURCE_NOT_READY:
            raise ProjectionSourceNotReady(
                f"authoritative company {event.aggregate_id} has not reached "
                f"entity version {event.aggregate_version}"
            )

        projection = plan.projection
        if projection is not None:
            physical_index = await self._index.ensure_initial_index()
            await self._index.put(
                physical_index,
                company_id=projection.company_id,
                entity_version=projection.entity_version,
                document=projection.document,
            )
            self._projector.record_applied(
                projection,
                physical_index=physical_index,
            )
            content_hash = projection.content_hash
            disposition = (
                ProjectionEventDisposition.REPAIRED
                if plan.disposition is ProjectionDisposition.REPAIR
                else ProjectionEventDisposition.APPLIED
            )
            entity_version = projection.entity_version
        else:
            content_hash = None
            entity_version = event.aggregate_version
            disposition = (
                ProjectionEventDisposition.STALE
                if plan.disposition is ProjectionDisposition.STALE
                else ProjectionEventDisposition.DUPLICATE_STATE
            )

        self._ledger.record_processed(
            ProcessedEventRecord(
                consumer_name=self._consumer_name,
                event_id=event.event_id,
                event_type=event.event_type,
                processed_at=datetime.now(UTC),
                result_hash=content_hash,
            )
        )
        return ProjectionEventResult(
            event_id=event.event_id,
            company_id=event.aggregate_id,
            disposition=disposition,
            entity_version=entity_version,
            content_hash=content_hash,
        )


@dataclass(frozen=True, slots=True)
class ProjectionWorkerBatchResult:
    received: int
    committed: int
    applied: int
    duplicates: int
    stale: int
    dead_lettered: int
    retryable_failures: int


class ProjectionConsumerWorker:
    """Processes Kafka batches without committing past a retryable partition failure."""

    def __init__(
        self,
        *,
        consumer: EventConsumer,
        processor: ProjectionEventProcessor,
        checkpoints: ConsumerCheckpointStore,
        dead_letters: DeadLetterStore,
        consumer_name: str,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not consumer_name.strip():
            raise ValueError("projection worker consumer name is required")
        self._consumer = consumer
        self._processor = processor
        self._checkpoints = checkpoints
        self._dead_letters = dead_letters
        self._consumer_name = consumer_name
        self._clock = clock or (lambda: datetime.now(UTC))

    async def run_once(
        self,
        *,
        limit: int = 100,
        timeout_ms: int = 1000,
    ) -> ProjectionWorkerBatchResult:
        consumed = await self._consumer.receive_batch(limit=limit, timeout_ms=timeout_ms)
        ordered = sorted(
            consumed,
            key=lambda item: (
                item.position.topic,
                item.position.partition,
                item.position.offset,
            ),
        )
        blocked_partitions: set[tuple[str, int]] = set()
        commit_positions: list[ConsumerPosition] = []
        applied = 0
        duplicates = 0
        stale = 0
        dead_lettered = 0
        retryable_failures = 0

        for item in ordered:
            partition_key = (item.position.topic, item.position.partition)
            if partition_key in blocked_partitions:
                continue
            try:
                result = await self._processor.process(item.envelope)
            except UnsupportedProjectionEvent as error:
                self._dead_letters.record_dead_letter(
                    DeadLetterEvent(
                        consumer_name=self._consumer_name,
                        event_id=item.envelope.event_id,
                        event_type=item.envelope.event_type,
                        body=item.envelope.body,
                        error_code="UNSUPPORTED_PROJECTION_EVENT",
                        error_detail=str(error),
                        failed_at=self._clock(),
                    )
                )
                dead_lettered += 1
            except Exception:
                blocked_partitions.add(partition_key)
                retryable_failures += 1
                continue
            else:
                if result.disposition in {
                    ProjectionEventDisposition.APPLIED,
                    ProjectionEventDisposition.REPAIRED,
                }:
                    applied += 1
                elif result.disposition is ProjectionEventDisposition.STALE:
                    stale += 1
                else:
                    duplicates += 1

            commit_positions.append(item.position)
            self._checkpoints.save_checkpoint(
                ConsumerCheckpoint(
                    consumer_name=self._consumer_name,
                    topic=item.position.topic,
                    partition=item.position.partition,
                    offset=item.position.offset + 1,
                    updated_at=self._clock(),
                )
            )

        await self._consumer.commit(tuple(commit_positions))
        return ProjectionWorkerBatchResult(
            received=len(consumed),
            committed=len(commit_positions),
            applied=applied,
            duplicates=duplicates,
            stale=stale,
            dead_lettered=dead_lettered,
            retryable_failures=retryable_failures,
        )
