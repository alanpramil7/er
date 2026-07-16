from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, cast
from uuid import UUID

import orjson
import pytest

from company_resolver.adapters.kafka import KafkaEventConsumer, KafkaEventProducer
from company_resolver.modules.events import (
    ConsumerPosition,
    EventEnvelope,
    decode_event,
    encode_event,
    topic_for_event_type,
)

pytestmark = pytest.mark.contract


class TopicPartitionLike(Protocol):
    topic: str
    partition: int


@dataclass(frozen=True, slots=True)
class RecordMetadata:
    topic: str
    partition: int
    offset: int


@dataclass(frozen=True, slots=True)
class KafkaRecord:
    topic: str
    partition: int
    offset: int
    key: bytes | None
    value: bytes | None


class RecordingKafkaConsumer:
    def __init__(self, record: KafkaRecord) -> None:
        self.record = record
        self.started = False
        self.stopped = False
        self.commits: list[Mapping[object, int] | None] = []

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def getmany(
        self,
        *partitions: object,
        timeout_ms: int = 0,
        max_records: int | None = None,
    ) -> Mapping[object, Sequence[KafkaRecord]]:
        del partitions, timeout_ms, max_records
        return {object(): (self.record,)}

    async def commit(self, offsets: Mapping[object, int] | None = None) -> None:
        self.commits.append(offsets)


class RecordingKafkaProducer:
    def __init__(self) -> None:
        self.started = False
        self.stopped = False
        self.sends: list[
            tuple[str, bytes | None, bytes | None, Sequence[tuple[str, bytes]] | None]
        ] = []

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def send_and_wait(
        self,
        topic: str,
        value: bytes | None = None,
        key: bytes | None = None,
        partition: int | None = None,
        timestamp_ms: int | None = None,
        headers: Sequence[tuple[str, bytes]] | None = None,
    ) -> RecordMetadata:
        del partition, timestamp_ms
        self.sends.append((topic, value, key, headers))
        return RecordMetadata(topic=topic, partition=1, offset=17)


def envelope() -> EventEnvelope:
    return EventEnvelope(
        event_id=UUID("00000000-0000-0000-0000-000000000001"),
        aggregate_type="canonical_company",
        aggregate_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
        aggregate_version=7,
        event_type="canonical.company.updated.v1",
        occurred_at=datetime(2026, 7, 17, 11, 59, tzinfo=UTC),
        body=b'{"company_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","entity_version":7}',
    )


def test_event_envelope_wire_contract_preserves_metadata_and_payload() -> None:
    event = envelope()

    encoded = encode_event(event)
    document = orjson.loads(encoded)

    assert isinstance(document, Mapping)
    assert document["envelope_version"] == 1
    assert document["event_id"] == "00000000-0000-0000-0000-000000000001"
    assert document["aggregate_id"] == "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    assert document["aggregate_version"] == 7
    assert document["event_type"] == "canonical.company.updated.v1"
    assert document["payload"] == {
        "company_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "entity_version": 7,
    }
    assert decode_event(encoded) == event


@pytest.mark.parametrize(
    ("event_type", "topic"),
    [
        ("source.recorded.v1", "source-recorded"),
        ("canonical.company.created.v1", "canonical-events"),
        ("canonical.assignment.created.v1", "canonical-events"),
        ("audit.search.executed.v1", "audit-events"),
        ("dead_letter.projection.failed.v1", "dead-letter-events"),
    ],
)
def test_event_type_has_a_stable_topic(event_type: str, topic: str) -> None:
    assert topic_for_event_type(event_type) == topic


def test_unknown_event_type_is_not_silently_routed() -> None:
    with pytest.raises(ValueError, match="no Kafka topic"):
        topic_for_event_type("identity.unknown.v1")


async def test_kafka_producer_uses_aggregate_uuid_bytes_as_partition_key() -> None:
    event = envelope()
    client = RecordingKafkaProducer()
    producer = KafkaEventProducer(client=client)

    await producer.start()
    receipt = await producer.publish(event)
    await producer.stop()

    assert client.started is True
    assert client.stopped is True
    assert receipt.topic == "canonical-events"
    assert receipt.partition == 1
    assert receipt.offset == 17
    assert len(client.sends) == 1
    topic, value, key, headers = client.sends[0]
    assert topic == "canonical-events"
    assert value is not None
    assert decode_event(value) == event
    assert key == event.aggregate_id.bytes
    assert headers == [
        ("event_id", str(event.event_id).encode()),
        ("event_type", event.event_type.encode()),
    ]


async def test_kafka_consumer_decodes_envelopes_and_commits_the_next_offset() -> None:
    event = envelope()
    client = RecordingKafkaConsumer(
        KafkaRecord(
            topic="canonical-events",
            partition=2,
            offset=41,
            key=event.aggregate_id.bytes,
            value=encode_event(event),
        )
    )
    consumer = KafkaEventConsumer(
        topics=("canonical-events",),
        group_id="projection-v1",
        client=client,
    )

    await consumer.start()
    consumed = await consumer.receive_batch(limit=10, timeout_ms=250)
    await consumer.commit(tuple(item.position for item in consumed))
    await consumer.stop()

    assert client.started is True
    assert client.stopped is True
    assert len(consumed) == 1
    assert consumed[0].envelope == event
    assert consumed[0].position == ConsumerPosition(
        topic="canonical-events",
        partition=2,
        offset=41,
    )
    assert len(client.commits) == 1
    offsets = client.commits[0]
    assert offsets is not None
    assert len(offsets) == 1
    topic_partition, offset = next(iter(offsets.items()))
    typed_partition = cast(TopicPartitionLike, topic_partition)
    assert (typed_partition.topic, typed_partition.partition, offset) == (
        "canonical-events",
        2,
        42,
    )
