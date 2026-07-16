from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from company_resolver.adapters.postgres.outbox import (
    PostgresConsumerCheckpointStore,
    PostgresDeadLetterStore,
    PostgresOutboxStore,
    PostgresProcessedEventLedger,
)
from company_resolver.modules.events import (
    ConsumerCheckpoint,
    DeadLetterEvent,
    ProcessedEventRecord,
)

pytestmark = pytest.mark.integration


class MutableClock:
    def __init__(self, current: datetime) -> None:
        self.current = current

    def __call__(self) -> datetime:
        return self.current


def insert_event(
    database_url: str,
    *,
    event_id: UUID,
    aggregate_id: UUID,
    event_type: str = "canonical.company.updated.v1",
) -> None:
    occurred_at = datetime(2026, 7, 17, 11, 59, tzinfo=UTC)
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO outbox_event (
                event_id, aggregate_type, aggregate_id, aggregate_version, event_type,
                payload, occurred_at, available_at
            ) VALUES (%s, 'canonical_company', %s, 7, %s, %s, %s, %s)
            """,
            (
                event_id,
                aggregate_id,
                event_type,
                Jsonb({"company_id": str(aggregate_id), "entity_version": 7}),
                occurred_at,
                occurred_at,
            ),
        )


def test_claim_lease_prevents_concurrent_delivery_and_stale_completion(
    database_url: str,
) -> None:
    event_id = UUID("00000000-0000-0000-0000-000000000001")
    aggregate_id = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    insert_event(database_url, event_id=event_id, aggregate_id=aggregate_id)
    clock = MutableClock(datetime(2026, 7, 17, 12, tzinfo=UTC))
    first_store = PostgresOutboxStore(database_url, clock=clock)
    second_store = PostgresOutboxStore(database_url, clock=clock)

    first_claim = first_store.claim_batch(limit=1, lease_duration=timedelta(minutes=1))[0]
    assert second_store.claim_batch(limit=1, lease_duration=timedelta(minutes=1)) == ()
    assert first_claim.destination == "canonical-events"
    assert first_claim.delivery_attempt == 1
    assert first_claim.envelope.body == (
        b'{"company_id":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","entity_version":7}'
    )

    clock.current += timedelta(minutes=2)
    replacement = second_store.claim_batch(limit=1, lease_duration=timedelta(minutes=1))[0]

    assert replacement.envelope == first_claim.envelope
    assert replacement.delivery_attempt == 2
    assert first_store.mark_delivered(first_claim, delivered_at=clock.current) is False
    assert second_store.mark_delivered(replacement, delivered_at=clock.current) is True
    assert second_store.claim_batch(limit=1, lease_duration=timedelta(minutes=1)) == ()

    with psycopg.connect(database_url) as connection:
        published_at = connection.execute(
            "SELECT published_at FROM outbox_event WHERE event_id = %s", (event_id,)
        ).fetchone()
        delivery = connection.execute(
            "SELECT status, attempt_count, delivered_at FROM outbox_delivery WHERE event_id = %s",
            (event_id,),
        ).fetchone()
    assert published_at == (clock.current,)
    assert delivery == ("delivered", 2, clock.current)


def test_failed_delivery_is_retried_only_after_backoff(database_url: str) -> None:
    event_id = UUID("00000000-0000-0000-0000-000000000002")
    aggregate_id = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
    insert_event(database_url, event_id=event_id, aggregate_id=aggregate_id)
    clock = MutableClock(datetime(2026, 7, 17, 12, tzinfo=UTC))
    store = PostgresOutboxStore(database_url, clock=clock)
    claim = store.claim_batch(limit=1, lease_duration=timedelta(minutes=1))[0]
    retry_at = clock.current + timedelta(seconds=30)

    assert store.mark_failed(
        claim,
        failed_at=clock.current,
        retry_at=retry_at,
        error="broker unavailable",
    )
    clock.current = retry_at - timedelta(microseconds=1)
    assert store.claim_batch(limit=1, lease_duration=timedelta(minutes=1)) == ()

    clock.current = retry_at
    retried = store.claim_batch(limit=1, lease_duration=timedelta(minutes=1))[0]

    assert retried.delivery_attempt == 2
    assert retried.envelope.body == claim.envelope.body


def test_skip_locked_claims_each_event_once_across_publishers(database_url: str) -> None:
    event_id = UUID("00000000-0000-0000-0000-000000000003")
    aggregate_id = UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")
    insert_event(database_url, event_id=event_id, aggregate_id=aggregate_id)
    claimed_at = datetime(2026, 7, 17, 12, tzinfo=UTC)

    def claim(store_factory: Callable[[], PostgresOutboxStore]) -> int:
        store = store_factory()
        return len(store.claim_batch(limit=1, lease_duration=timedelta(minutes=1)))

    def fixed_clock() -> datetime:
        return claimed_at

    def factory() -> PostgresOutboxStore:
        return PostgresOutboxStore(database_url, clock=fixed_clock)

    with ThreadPoolExecutor(max_workers=2) as executor:
        counts = tuple(executor.map(claim, (factory, factory)))

    assert sum(counts) == 1


def test_processed_event_ledger_deduplicates_per_consumer(database_url: str) -> None:
    ledger = PostgresProcessedEventLedger(database_url)
    processed = ProcessedEventRecord(
        consumer_name="projection-v1",
        event_id=UUID("00000000-0000-0000-0000-000000000004"),
        event_type="canonical.company.updated.v1",
        processed_at=datetime(2026, 7, 17, 12, tzinfo=UTC),
        result_hash=b"projection-hash",
    )

    assert ledger.record_processed(processed) is True
    assert ledger.record_processed(processed) is False
    assert ledger.already_processed(
        consumer_name=processed.consumer_name,
        event_id=processed.event_id,
    )
    assert not ledger.already_processed(
        consumer_name="another-consumer",
        event_id=processed.event_id,
    )


def test_consumer_checkpoint_only_moves_forward(database_url: str) -> None:
    store = PostgresConsumerCheckpointStore(database_url)
    now = datetime(2026, 7, 17, 12, tzinfo=UTC)
    latest = ConsumerCheckpoint(
        consumer_name="projection-v1",
        topic="canonical-events",
        partition=2,
        offset=42,
        updated_at=now,
    )
    stale = ConsumerCheckpoint(
        consumer_name="projection-v1",
        topic="canonical-events",
        partition=2,
        offset=41,
        updated_at=now + timedelta(seconds=1),
    )

    assert store.save_checkpoint(latest) is True
    assert store.save_checkpoint(stale) is False
    assert store.load_checkpoint(
        consumer_name="projection-v1",
        topic="canonical-events",
        partition=2,
    ) == latest


def test_dead_letter_store_preserves_failed_event_payload(database_url: str) -> None:
    store = PostgresDeadLetterStore(database_url)
    failed = DeadLetterEvent(
        consumer_name="projection-v1",
        event_id=UUID("00000000-0000-0000-0000-000000000005"),
        event_type="canonical.company.updated.v1",
        body=b'{"company_id":"dddddddd-dddd-dddd-dddd-dddddddddddd","entity_version":9}',
        error_code="PROJECTION_REJECTED",
        error_detail="mapping rejected the event",
        failed_at=datetime(2026, 7, 17, 12, tzinfo=UTC),
        retry_count=3,
    )

    dead_letter_id = store.record_dead_letter(failed)

    with psycopg.connect(database_url) as connection:
        stored = connection.execute(
            """
            SELECT consumer_name, event_id, event_type, payload, error_code,
                   error_detail, failed_at, retry_count
            FROM dead_letter_event
            WHERE dead_letter_id = %s
            """,
            (dead_letter_id,),
        ).fetchone()
    assert stored == (
        failed.consumer_name,
        failed.event_id,
        failed.event_type,
        {
            "company_id": "dddddddd-dddd-dddd-dddd-dddddddddddd",
            "entity_version": 9,
        },
        failed.error_code,
        failed.error_detail,
        failed.failed_at,
        failed.retry_count,
    )
