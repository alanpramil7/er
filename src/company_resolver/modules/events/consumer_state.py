from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

import orjson


@dataclass(frozen=True, slots=True)
class ProcessedEventRecord:
    consumer_name: str
    event_id: UUID
    event_type: str
    processed_at: datetime
    result_hash: bytes | None = None

    def __post_init__(self) -> None:
        if not self.consumer_name or not self.event_type:
            raise ValueError("processed event consumer and type are required")
        _require_aware(self.processed_at, "processed event time")


@dataclass(frozen=True, slots=True)
class ConsumerCheckpoint:
    consumer_name: str
    topic: str
    partition: int
    offset: int
    updated_at: datetime

    def __post_init__(self) -> None:
        if not self.consumer_name or not self.topic:
            raise ValueError("checkpoint consumer and topic are required")
        if self.partition < 0 or self.offset < 0:
            raise ValueError("checkpoint partition and offset cannot be negative")
        _require_aware(self.updated_at, "checkpoint update time")


@dataclass(frozen=True, slots=True)
class DeadLetterEvent:
    consumer_name: str
    event_id: UUID | None
    event_type: str | None
    body: bytes
    error_code: str
    error_detail: str
    failed_at: datetime
    retry_count: int = 0

    def __post_init__(self) -> None:
        if not self.consumer_name or not self.error_code or not self.error_detail:
            raise ValueError("dead letter consumer and error details are required")
        if self.retry_count < 0:
            raise ValueError("dead letter retry count cannot be negative")
        _require_aware(self.failed_at, "dead letter failure time")
        try:
            payload = orjson.loads(self.body)
        except orjson.JSONDecodeError as error:
            raise ValueError("dead letter body must contain valid JSON") from error
        if not isinstance(payload, dict):
            raise ValueError("dead letter body must contain a JSON object")


class ProcessedEventLedger(Protocol):
    def already_processed(self, *, consumer_name: str, event_id: UUID) -> bool: ...

    def record_processed(self, event: ProcessedEventRecord) -> bool: ...


class ConsumerCheckpointStore(Protocol):
    def load_checkpoint(
        self,
        *,
        consumer_name: str,
        topic: str,
        partition: int,
    ) -> ConsumerCheckpoint | None: ...

    def save_checkpoint(self, checkpoint: ConsumerCheckpoint) -> bool: ...


class DeadLetterStore(Protocol):
    def record_dead_letter(self, event: DeadLetterEvent) -> UUID: ...


def _require_aware(value: datetime, label: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be timezone-aware")
