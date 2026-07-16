from dataclasses import dataclass
from datetime import datetime
from typing import cast
from uuid import UUID

import orjson


class InvalidEventEnvelope(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class EventEnvelope:
    """Transport-neutral event metadata with an unchanged JSON object body."""

    event_id: UUID
    aggregate_type: str
    aggregate_id: UUID
    aggregate_version: int
    event_type: str
    occurred_at: datetime
    body: bytes
    envelope_version: int = 1

    def __post_init__(self) -> None:
        if self.envelope_version != 1:
            raise InvalidEventEnvelope("unsupported event envelope version")
        if not self.aggregate_type or not self.event_type:
            raise InvalidEventEnvelope("event and aggregate types are required")
        if self.aggregate_version < 0:
            raise InvalidEventEnvelope("aggregate version cannot be negative")
        if self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:
            raise InvalidEventEnvelope("event occurrence time must be timezone-aware")
        try:
            payload = orjson.loads(self.body)
        except orjson.JSONDecodeError as error:
            raise InvalidEventEnvelope("event body must contain valid JSON") from error
        if not isinstance(payload, dict):
            raise InvalidEventEnvelope("event body must contain a JSON object")


@dataclass(frozen=True, slots=True)
class TransportReceipt:
    topic: str
    partition: int
    offset: int


def encode_event(event: EventEnvelope) -> bytes:
    """Encode an envelope while embedding its existing JSON body without reserializing it."""

    return orjson.dumps(
        {
            "aggregate_id": str(event.aggregate_id),
            "aggregate_type": event.aggregate_type,
            "aggregate_version": event.aggregate_version,
            "envelope_version": event.envelope_version,
            "event_id": str(event.event_id),
            "event_type": event.event_type,
            "occurred_at": event.occurred_at.isoformat(),
            "payload": orjson.Fragment(event.body),
        },
        option=orjson.OPT_SORT_KEYS,
    )


def decode_event(encoded: bytes) -> EventEnvelope:
    try:
        loaded = orjson.loads(encoded)
    except orjson.JSONDecodeError as error:
        raise InvalidEventEnvelope("event envelope must contain valid JSON") from error
    if not isinstance(loaded, dict):
        raise InvalidEventEnvelope("event envelope must contain a JSON object")
    document = cast(dict[str, object], loaded)
    try:
        envelope_version = _integer_field(document, "envelope_version")
        event_id = _uuid_field(document, "event_id")
        aggregate_id = _uuid_field(document, "aggregate_id")
        aggregate_type = _string_field(document, "aggregate_type")
        aggregate_version = _integer_field(document, "aggregate_version")
        event_type = _string_field(document, "event_type")
        occurred_at = datetime.fromisoformat(_string_field(document, "occurred_at"))
        payload = document["payload"]
    except (KeyError, ValueError) as error:
        raise InvalidEventEnvelope("event envelope fields are invalid") from error
    if not isinstance(payload, dict):
        raise InvalidEventEnvelope("event payload must contain a JSON object")
    return EventEnvelope(
        event_id=event_id,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        aggregate_version=aggregate_version,
        event_type=event_type,
        occurred_at=occurred_at,
        body=orjson.dumps(payload, option=orjson.OPT_SORT_KEYS),
        envelope_version=envelope_version,
    )


def _string_field(document: dict[str, object], name: str) -> str:
    value = document[name]
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _integer_field(document: dict[str, object], name: str) -> int:
    value = document[name]
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    return value


def _uuid_field(document: dict[str, object], name: str) -> UUID:
    return UUID(_string_field(document, name))
