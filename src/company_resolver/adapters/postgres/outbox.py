from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import orjson
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from company_resolver.modules.events import (
    ConsumerCheckpoint,
    DeadLetterEvent,
    EventEnvelope,
    OutboxClaim,
    ProcessedEventRecord,
)

Row = dict[str, Any]

_CLAIM_SQL = """
SELECT
    e.event_id,
    e.aggregate_type,
    e.aggregate_id,
    e.aggregate_version,
    e.event_type,
    e.payload,
    e.occurred_at,
    CASE
        WHEN e.event_type = 'source.recorded'
             OR e.event_type LIKE 'source.recorded.%%' THEN 'source-recorded'
        WHEN e.event_type LIKE 'canonical.%%' THEN 'canonical-events'
        WHEN e.event_type LIKE 'audit.%%' THEN 'audit-events'
    END AS destination
FROM outbox_event AS e
LEFT JOIN outbox_delivery AS d
    ON d.event_id = e.event_id
    AND d.destination = (
        CASE
            WHEN e.event_type = 'source.recorded'
                 OR e.event_type LIKE 'source.recorded.%%' THEN 'source-recorded'
            WHEN e.event_type LIKE 'canonical.%%' THEN 'canonical-events'
            WHEN e.event_type LIKE 'audit.%%' THEN 'audit-events'
        END
    )
WHERE e.published_at IS NULL
  AND e.available_at <= %s
  AND (
      CASE
          WHEN e.event_type = 'source.recorded'
               OR e.event_type LIKE 'source.recorded.%%' THEN 'source-recorded'
          WHEN e.event_type LIKE 'canonical.%%' THEN 'canonical-events'
          WHEN e.event_type LIKE 'audit.%%' THEN 'audit-events'
      END
  ) IS NOT NULL
  AND (
      d.event_id IS NULL
      OR d.status = 'failed'
      OR (
          d.status = 'pending'
          AND (d.last_attempt_at IS NULL OR d.last_attempt_at <= %s)
      )
  )
ORDER BY e.occurred_at, e.event_id
FOR UPDATE OF e SKIP LOCKED
LIMIT %s
"""


def _utc_now() -> datetime:
    return datetime.now(UTC)


class PostgresOutboxStore:
    """Lease-based PostgreSQL outbox claims using delivery attempts as fencing tokens."""

    def __init__(
        self,
        database_url: str,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._database_url = database_url
        self._clock = clock

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def claim_batch(
        self,
        *,
        limit: int,
        lease_duration: timedelta,
    ) -> tuple[OutboxClaim, ...]:
        if limit < 1 or limit > 1000:
            raise ValueError("outbox claim limit must be between 1 and 1000")
        if lease_duration <= timedelta(0):
            raise ValueError("outbox lease duration must be positive")
        claimed_at = self._clock()
        self._require_aware(claimed_at, "claim time")
        lease_before = claimed_at - lease_duration
        lease_expires_at = claimed_at + lease_duration
        claims: list[OutboxClaim] = []

        with self._connect() as connection:
            rows = connection.execute(
                _CLAIM_SQL,
                (claimed_at, lease_before, limit),
            ).fetchall()

            for row in rows:
                event_id = cast(UUID, row["event_id"])
                destination = cast(str, row["destination"])
                aggregate_id = cast(UUID, row["aggregate_id"])
                delivery = connection.execute(
                    """
                    INSERT INTO outbox_delivery (
                        event_id, destination, delivery_key, status, attempt_count,
                        last_attempt_at, delivered_at, last_error
                    ) VALUES (%s, %s, %s, 'pending', 1, %s, NULL, NULL)
                    ON CONFLICT (event_id, destination) DO UPDATE SET
                        delivery_key = EXCLUDED.delivery_key,
                        status = 'pending',
                        attempt_count = outbox_delivery.attempt_count + 1,
                        last_attempt_at = EXCLUDED.last_attempt_at,
                        delivered_at = NULL,
                        last_error = NULL
                    WHERE outbox_delivery.status = 'failed'
                       OR (
                           outbox_delivery.status = 'pending'
                           AND (
                               outbox_delivery.last_attempt_at IS NULL
                               OR outbox_delivery.last_attempt_at <= %s
                           )
                       )
                    RETURNING attempt_count
                    """,
                    (event_id, destination, str(aggregate_id), claimed_at, lease_before),
                ).fetchone()
                if delivery is None:
                    continue
                connection.execute(
                    """
                    UPDATE outbox_event
                    SET attempt_count = attempt_count + 1, last_error = NULL
                    WHERE event_id = %s
                    """,
                    (event_id,),
                )
                claims.append(
                    OutboxClaim(
                        envelope=EventEnvelope(
                            event_id=event_id,
                            aggregate_type=cast(str, row["aggregate_type"]),
                            aggregate_id=aggregate_id,
                            aggregate_version=cast(int, row["aggregate_version"]),
                            event_type=cast(str, row["event_type"]),
                            occurred_at=cast(datetime, row["occurred_at"]),
                            body=orjson.dumps(row["payload"], option=orjson.OPT_SORT_KEYS),
                        ),
                        destination=destination,
                        delivery_attempt=cast(int, delivery["attempt_count"]),
                        claimed_at=claimed_at,
                        lease_expires_at=lease_expires_at,
                    )
                )
        return tuple(claims)

    def mark_delivered(self, claim: OutboxClaim, *, delivered_at: datetime) -> bool:
        self._require_aware(delivered_at, "delivery time")
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE outbox_delivery
                SET status = 'delivered', delivered_at = %s, last_error = NULL
                WHERE event_id = %s
                  AND destination = %s
                  AND status = 'pending'
                  AND attempt_count = %s
                  AND last_attempt_at = %s
                """,
                (
                    delivered_at,
                    claim.envelope.event_id,
                    claim.destination,
                    claim.delivery_attempt,
                    claim.claimed_at,
                ),
            )
            if cursor.rowcount != 1:
                return False
            connection.execute(
                """
                UPDATE outbox_event
                SET published_at = %s, last_error = NULL
                WHERE event_id = %s AND published_at IS NULL
                """,
                (delivered_at, claim.envelope.event_id),
            )
        return True

    def mark_failed(
        self,
        claim: OutboxClaim,
        *,
        failed_at: datetime,
        retry_at: datetime,
        error: str,
    ) -> bool:
        self._require_aware(failed_at, "failure time")
        self._require_aware(retry_at, "retry time")
        if retry_at < failed_at:
            raise ValueError("outbox retry time cannot precede failure time")
        if not error:
            raise ValueError("outbox delivery failure must include an error")
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE outbox_delivery
                SET status = 'failed', last_attempt_at = %s, last_error = %s
                WHERE event_id = %s
                  AND destination = %s
                  AND status = 'pending'
                  AND attempt_count = %s
                  AND last_attempt_at = %s
                """,
                (
                    failed_at,
                    error,
                    claim.envelope.event_id,
                    claim.destination,
                    claim.delivery_attempt,
                    claim.claimed_at,
                ),
            )
            if cursor.rowcount != 1:
                return False
            connection.execute(
                """
                UPDATE outbox_event
                SET available_at = %s, last_error = %s
                WHERE event_id = %s AND published_at IS NULL
                """,
                (retry_at, error, claim.envelope.event_id),
            )
        return True

    @staticmethod
    def _require_aware(value: datetime, label: str) -> None:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"outbox {label} must be timezone-aware")


class PostgresProcessedEventLedger:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def already_processed(self, *, consumer_name: str, event_id: UUID) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM processed_event
                    WHERE consumer_name = %s AND event_id = %s
                ) AS already_processed
                """,
                (consumer_name, event_id),
            ).fetchone()
        if row is None:
            raise RuntimeError("processed event lookup returned no result")
        return cast(bool, row["already_processed"])

    def record_processed(self, event: ProcessedEventRecord) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO processed_event (
                    consumer_name, event_id, event_type, processed_at, result_hash
                ) VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (consumer_name, event_id) DO NOTHING
                """,
                (
                    event.consumer_name,
                    event.event_id,
                    event.event_type,
                    event.processed_at,
                    event.result_hash,
                ),
            )
        return cursor.rowcount == 1


class PostgresConsumerCheckpointStore:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def load_checkpoint(
        self,
        *,
        consumer_name: str,
        topic: str,
        partition: int,
    ) -> ConsumerCheckpoint | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT consumer_name, topic, partition_id, offset_value, updated_at
                FROM consumer_checkpoint
                WHERE consumer_name = %s AND topic = %s AND partition_id = %s
                """,
                (consumer_name, topic, partition),
            ).fetchone()
        if row is None:
            return None
        return ConsumerCheckpoint(
            consumer_name=cast(str, row["consumer_name"]),
            topic=cast(str, row["topic"]),
            partition=cast(int, row["partition_id"]),
            offset=cast(int, row["offset_value"]),
            updated_at=cast(datetime, row["updated_at"]),
        )

    def save_checkpoint(self, checkpoint: ConsumerCheckpoint) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                INSERT INTO consumer_checkpoint (
                    consumer_name, topic, partition_id, offset_value, updated_at
                ) VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (consumer_name, topic, partition_id) DO UPDATE SET
                    offset_value = EXCLUDED.offset_value,
                    updated_at = EXCLUDED.updated_at
                WHERE consumer_checkpoint.offset_value < EXCLUDED.offset_value
                RETURNING offset_value
                """,
                (
                    checkpoint.consumer_name,
                    checkpoint.topic,
                    checkpoint.partition,
                    checkpoint.offset,
                    checkpoint.updated_at,
                ),
            ).fetchone()
        return row is not None


class PostgresDeadLetterStore:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def record_dead_letter(self, event: DeadLetterEvent) -> UUID:
        payload = orjson.loads(event.body)
        with self._connect() as connection:
            row = connection.execute(
                """
                INSERT INTO dead_letter_event (
                    consumer_name, event_id, event_type, payload, error_code,
                    error_detail, failed_at, retry_count
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING dead_letter_id
                """,
                (
                    event.consumer_name,
                    event.event_id,
                    event.event_type,
                    Jsonb(payload),
                    event.error_code,
                    event.error_detail,
                    event.failed_at,
                    event.retry_count,
                ),
            ).fetchone()
        if row is None:
            raise RuntimeError("dead letter insert returned no identity")
        return cast(UUID, row["dead_letter_id"])
