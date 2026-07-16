from collections.abc import Mapping, Sequence
from typing import Protocol, cast

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer  # pyright: ignore[reportMissingTypeStubs]
from aiokafka.structs import TopicPartition  # pyright: ignore[reportMissingTypeStubs]

from company_resolver.modules.events.model import (
    EventEnvelope,
    InvalidEventEnvelope,
    TransportReceipt,
    decode_event,
    encode_event,
)
from company_resolver.modules.events.routing import topic_for_event_type
from company_resolver.modules.events.transport import ConsumedEvent, ConsumerPosition


class KafkaRecordMetadata(Protocol):
    @property
    def topic(self) -> str: ...

    @property
    def partition(self) -> int: ...

    @property
    def offset(self) -> int: ...


class KafkaConsumerRecord(Protocol):
    @property
    def topic(self) -> str: ...

    @property
    def partition(self) -> int: ...

    @property
    def offset(self) -> int: ...

    @property
    def key(self) -> bytes | None: ...

    @property
    def value(self) -> bytes | None: ...


class KafkaProducerClient(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def send_and_wait(
        self,
        topic: str,
        value: bytes | None = None,
        key: bytes | None = None,
        partition: int | None = None,
        timestamp_ms: int | None = None,
        headers: Sequence[tuple[str, bytes]] | None = None,
    ) -> KafkaRecordMetadata: ...


class KafkaConsumerClient(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def getmany(
        self,
        *partitions: object,
        timeout_ms: int = 0,
        max_records: int | None = None,
    ) -> Mapping[object, Sequence[KafkaConsumerRecord]]: ...

    async def commit(self, offsets: Mapping[object, int] | None = None) -> None: ...


class KafkaEventProducer:
    """Idempotent aiokafka producer for durable domain event envelopes."""

    def __init__(
        self,
        *,
        bootstrap_servers: str = "127.0.0.1:59092",
        client_id: str = "company-resolver-outbox",
        retry_backoff_ms: int = 100,
        request_timeout_ms: int = 40_000,
        client: KafkaProducerClient | None = None,
    ) -> None:
        if retry_backoff_ms < 0:
            raise ValueError("Kafka retry backoff cannot be negative")
        if request_timeout_ms < 1:
            raise ValueError("Kafka request timeout must be positive")
        self._bootstrap_servers = bootstrap_servers
        self._client_id = client_id
        self._retry_backoff_ms = retry_backoff_ms
        self._request_timeout_ms = request_timeout_ms
        self._client = client
        self._started = False

    async def start(self) -> None:
        if self._started:
            return
        if self._client is None:
            self._client = cast(
                KafkaProducerClient,
                AIOKafkaProducer(
                    bootstrap_servers=self._bootstrap_servers,
                    client_id=self._client_id,
                    acks="all",
                    enable_idempotence=True,
                    retry_backoff_ms=self._retry_backoff_ms,
                    request_timeout_ms=self._request_timeout_ms,
                ),
            )
        await self._client.start()
        self._started = True

    async def stop(self) -> None:
        if not self._started or self._client is None:
            return
        await self._client.stop()
        self._started = False

    async def publish(self, event: EventEnvelope) -> TransportReceipt:
        if not self._started or self._client is None:
            raise RuntimeError("Kafka event producer must be started before publishing")
        topic = topic_for_event_type(event.event_type)
        metadata = await self._client.send_and_wait(
            topic,
            value=encode_event(event),
            key=event.aggregate_id.bytes,
            headers=[
                ("event_id", str(event.event_id).encode()),
                ("event_type", event.event_type.encode()),
            ],
        )
        return TransportReceipt(
            topic=metadata.topic,
            partition=metadata.partition,
            offset=metadata.offset,
        )


class KafkaEventConsumer:
    """Manual-commit aiokafka consumer that returns transport-neutral envelopes."""

    def __init__(
        self,
        *,
        topics: tuple[str, ...],
        group_id: str,
        bootstrap_servers: str = "127.0.0.1:59092",
        client_id: str = "company-resolver-events",
        auto_offset_reset: str = "earliest",
        client: KafkaConsumerClient | None = None,
    ) -> None:
        if not topics or any(not topic for topic in topics):
            raise ValueError("at least one Kafka topic is required")
        if not group_id:
            raise ValueError("Kafka consumer group is required")
        self._topics = topics
        self._group_id = group_id
        self._bootstrap_servers = bootstrap_servers
        self._client_id = client_id
        self._auto_offset_reset = auto_offset_reset
        self._client = client
        self._started = False

    async def start(self) -> None:
        if self._started:
            return
        if self._client is None:
            self._client = cast(
                KafkaConsumerClient,
                AIOKafkaConsumer(
                    *self._topics,
                    bootstrap_servers=self._bootstrap_servers,
                    client_id=self._client_id,
                    group_id=self._group_id,
                    auto_offset_reset=self._auto_offset_reset,
                    enable_auto_commit=False,
                    isolation_level="read_committed",
                ),
            )
        await self._client.start()
        self._started = True

    async def stop(self) -> None:
        if not self._started or self._client is None:
            return
        await self._client.stop()
        self._started = False

    async def receive_batch(
        self,
        *,
        limit: int = 100,
        timeout_ms: int = 1000,
    ) -> tuple[ConsumedEvent, ...]:
        if not self._started or self._client is None:
            raise RuntimeError("Kafka event consumer must be started before receiving")
        if limit < 1 or limit > 1000:
            raise ValueError("Kafka receive limit must be between 1 and 1000")
        if timeout_ms < 0:
            raise ValueError("Kafka receive timeout cannot be negative")
        batches = await self._client.getmany(timeout_ms=timeout_ms, max_records=limit)
        consumed: list[ConsumedEvent] = []
        for records in batches.values():
            for record in records:
                if record.value is None:
                    raise InvalidEventEnvelope("Kafka event value cannot be null")
                envelope = decode_event(record.value)
                if record.key != envelope.aggregate_id.bytes:
                    raise InvalidEventEnvelope("Kafka event key does not match aggregate UUID")
                consumed.append(
                    ConsumedEvent(
                        envelope=envelope,
                        position=ConsumerPosition(
                            topic=record.topic,
                            partition=record.partition,
                            offset=record.offset,
                        ),
                    )
                )
        return tuple(consumed)

    async def commit(self, positions: tuple[ConsumerPosition, ...]) -> None:
        if not self._started or self._client is None:
            raise RuntimeError("Kafka event consumer must be started before committing")
        offsets: dict[object, int] = {}
        for position in positions:
            topic_partition: object = TopicPartition(position.topic, position.partition)
            offsets[topic_partition] = max(offsets.get(topic_partition, 0), position.offset + 1)
        if offsets:
            await self._client.commit(offsets)
