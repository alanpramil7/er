from datetime import UTC, datetime, timedelta
from uuid import UUID

from company_resolver.modules.events import (
    EventEnvelope,
    OutboxClaim,
    OutboxPublisher,
    PublishBatchResult,
    RetryPolicy,
    TransportReceipt,
)


class RecordingOutboxStore:
    def __init__(self, claims: tuple[OutboxClaim, ...]) -> None:
        self.claims = claims
        self.claim_limits: list[tuple[int, timedelta]] = []
        self.delivered: list[tuple[OutboxClaim, datetime]] = []
        self.failed: list[tuple[OutboxClaim, datetime, datetime, str]] = []

    def claim_batch(
        self,
        *,
        limit: int,
        lease_duration: timedelta,
    ) -> tuple[OutboxClaim, ...]:
        self.claim_limits.append((limit, lease_duration))
        return self.claims[:limit]

    def mark_delivered(self, claim: OutboxClaim, *, delivered_at: datetime) -> bool:
        self.delivered.append((claim, delivered_at))
        return True

    def mark_failed(
        self,
        claim: OutboxClaim,
        *,
        failed_at: datetime,
        retry_at: datetime,
        error: str,
    ) -> bool:
        self.failed.append((claim, failed_at, retry_at, error))
        return True


class RecordingProducer:
    def __init__(self, *, failing_event_id: UUID | None = None) -> None:
        self.published: list[EventEnvelope] = []
        self.failing_event_id = failing_event_id

    async def publish(self, event: EventEnvelope) -> TransportReceipt:
        self.published.append(event)
        if event.event_id == self.failing_event_id:
            raise RuntimeError("broker unavailable")
        return TransportReceipt(topic="canonical-events", partition=2, offset=41)


def canonical_claim() -> OutboxClaim:
    claimed_at = datetime(2026, 7, 17, 12, tzinfo=UTC)
    return OutboxClaim(
        envelope=EventEnvelope(
            event_id=UUID("00000000-0000-0000-0000-000000000001"),
            aggregate_type="canonical_company",
            aggregate_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
            aggregate_version=7,
            event_type="canonical.company.updated.v1",
            occurred_at=datetime(2026, 7, 17, 11, 59, tzinfo=UTC),
            body=b'{"company_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","entity_version":7}',
        ),
        destination="canonical-events",
        delivery_attempt=1,
        claimed_at=claimed_at,
        lease_expires_at=claimed_at + timedelta(minutes=1),
    )


async def test_publish_batch_sends_claimed_event_and_marks_it_delivered() -> None:
    claim = canonical_claim()
    store = RecordingOutboxStore((claim,))
    producer = RecordingProducer()
    completed_at = datetime(2026, 7, 17, 12, 0, 5, tzinfo=UTC)
    publisher = OutboxPublisher(
        outbox=store,
        producer=producer,
        lease_duration=timedelta(minutes=1),
        clock=lambda: completed_at,
    )

    result = await publisher.publish_batch(limit=25)

    assert result == PublishBatchResult(claimed=1, delivered=1, failed=0, stale=0)
    assert store.claim_limits == [(25, timedelta(minutes=1))]
    assert producer.published == [claim.envelope]
    assert store.delivered == [(claim, completed_at)]
    assert store.failed == []


async def test_publish_batch_records_failure_with_backoff_and_continues() -> None:
    first = canonical_claim()
    second = OutboxClaim(
        envelope=EventEnvelope(
            event_id=UUID("00000000-0000-0000-0000-000000000002"),
            aggregate_type="canonical_company",
            aggregate_id=UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"),
            aggregate_version=3,
            event_type="canonical.assignment.created.v1",
            occurred_at=first.envelope.occurred_at,
            body=b'{"entity_version":3}',
        ),
        destination="canonical-events",
        delivery_attempt=4,
        claimed_at=first.claimed_at,
        lease_expires_at=first.lease_expires_at,
    )
    store = RecordingOutboxStore((first, second))
    producer = RecordingProducer(failing_event_id=first.envelope.event_id)
    failed_at = datetime(2026, 7, 17, 12, 0, 5, tzinfo=UTC)
    publisher = OutboxPublisher(
        outbox=store,
        producer=producer,
        lease_duration=timedelta(minutes=1),
        retry_policy=RetryPolicy(
            initial_delay=timedelta(seconds=5),
            maximum_delay=timedelta(seconds=30),
        ),
        clock=lambda: failed_at,
    )

    result = await publisher.publish_batch(limit=25)

    assert result == PublishBatchResult(claimed=2, delivered=1, failed=1, stale=0)
    assert producer.published == [first.envelope, second.envelope]
    assert store.delivered == [(second, failed_at)]
    assert store.failed == [
        (first, failed_at, failed_at + timedelta(seconds=5), "broker unavailable")
    ]
