from dataclasses import dataclass
from typing import Protocol

from company_resolver.modules.events.model import EventEnvelope, TransportReceipt


@dataclass(frozen=True, slots=True)
class ConsumerPosition:
    topic: str
    partition: int
    offset: int


@dataclass(frozen=True, slots=True)
class ConsumedEvent:
    envelope: EventEnvelope
    position: ConsumerPosition


class EventProducer(Protocol):
    async def publish(self, event: EventEnvelope) -> TransportReceipt: ...


class EventConsumer(Protocol):
    async def receive_batch(
        self,
        *,
        limit: int = 100,
        timeout_ms: int = 1000,
    ) -> tuple[ConsumedEvent, ...]: ...

    async def commit(self, positions: tuple[ConsumerPosition, ...]) -> None: ...
