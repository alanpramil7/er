from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from company_resolver.modules.events.model import EventEnvelope
from company_resolver.modules.events.transport import EventProducer


@dataclass(frozen=True, slots=True)
class OutboxClaim:
    envelope: EventEnvelope
    destination: str
    delivery_attempt: int
    claimed_at: datetime
    lease_expires_at: datetime


class OutboxStore(Protocol):
    def claim_batch(
        self,
        *,
        limit: int,
        lease_duration: timedelta,
    ) -> tuple[OutboxClaim, ...]: ...

    def mark_delivered(self, claim: OutboxClaim, *, delivered_at: datetime) -> bool: ...

    def mark_failed(
        self,
        claim: OutboxClaim,
        *,
        failed_at: datetime,
        retry_at: datetime,
        error: str,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    initial_delay: timedelta = timedelta(seconds=1)
    maximum_delay: timedelta = timedelta(minutes=5)

    def __post_init__(self) -> None:
        if self.initial_delay <= timedelta(0):
            raise ValueError("initial retry delay must be positive")
        if self.maximum_delay < self.initial_delay:
            raise ValueError("maximum retry delay cannot be shorter than the initial delay")

    def delay_for(self, delivery_attempt: int) -> timedelta:
        if delivery_attempt < 1:
            raise ValueError("delivery attempt must be positive")
        multiplier = 1 << (delivery_attempt - 1)
        return min(self.initial_delay * multiplier, self.maximum_delay)


@dataclass(frozen=True, slots=True)
class PublishBatchResult:
    claimed: int
    delivered: int
    failed: int
    stale: int


def _utc_now() -> datetime:
    return datetime.now(UTC)


_DEFAULT_RETRY_POLICY = RetryPolicy()


class OutboxPublisher:
    def __init__(
        self,
        *,
        outbox: OutboxStore,
        producer: EventProducer,
        lease_duration: timedelta = timedelta(minutes=1),
        retry_policy: RetryPolicy = _DEFAULT_RETRY_POLICY,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if lease_duration <= timedelta(0):
            raise ValueError("outbox lease duration must be positive")
        self._outbox = outbox
        self._producer = producer
        self._lease_duration = lease_duration
        self._retry_policy = retry_policy
        self._clock = clock

    async def publish_batch(self, *, limit: int = 100) -> PublishBatchResult:
        if limit < 1 or limit > 1000:
            raise ValueError("outbox publish limit must be between 1 and 1000")
        claims = self._outbox.claim_batch(limit=limit, lease_duration=self._lease_duration)
        delivered = 0
        failed = 0
        stale = 0
        for claim in claims:
            try:
                await self._producer.publish(claim.envelope)
            except Exception as error:
                failed_at = self._clock()
                message = str(error) or type(error).__name__
                retry_at = failed_at + self._retry_policy.delay_for(claim.delivery_attempt)
                if self._outbox.mark_failed(
                    claim,
                    failed_at=failed_at,
                    retry_at=retry_at,
                    error=message,
                ):
                    failed += 1
                else:
                    stale += 1
                continue

            if self._outbox.mark_delivered(claim, delivered_at=self._clock()):
                delivered += 1
            else:
                stale += 1
        return PublishBatchResult(
            claimed=len(claims),
            delivered=delivered,
            failed=failed,
            stale=stale,
        )
