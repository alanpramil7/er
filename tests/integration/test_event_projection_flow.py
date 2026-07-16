import asyncio
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from opensearchpy import AsyncOpenSearch

from company_resolver.adapters.kafka import KafkaEventConsumer, KafkaEventProducer
from company_resolver.adapters.opensearch.projection_index import OpenSearchProjectionIndex
from company_resolver.adapters.postgres.outbox import PostgresProcessedEventLedger
from company_resolver.adapters.postgres.projection import (
    PostgresCompanyProjectionSource,
    PostgresProjectionStateStore,
)
from company_resolver.modules.events import ConsumedEvent, EventEnvelope
from company_resolver.modules.projection import CompanyProjector
from company_resolver.modules.projection.worker import (
    ProjectionEventDisposition,
    ProjectionEventProcessor,
)

pytestmark = pytest.mark.integration


def insert_version_two_company(database_url: str, company_id: UUID, now: datetime) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO canonical_company (
                company_id, current_entity_version, created_at, updated_at,
                residency_partition, security_classification
            ) VALUES (%s, 2, %s, %s, 'UK', 'INTERNAL')
            """,
            (company_id, now, now),
        )
        for version in (1, 2):
            connection.execute(
                """
                INSERT INTO canonical_company_version (
                    company_id, entity_version, preferred_legal_name, jurisdiction_code,
                    legal_form_code, lifecycle_status, survivorship_ruleset_version,
                    effective_at, recorded_at, profile_hash
                ) VALUES (%s, %s, 'Kafka Acme plc', 'GB', 'PLC', 'active',
                          'survivorship-v1', %s, %s, %s)
                """,
                (company_id, version, now, now, sha256(f"profile-{version}".encode()).digest()),
            )
        connection.execute(
            """
            INSERT INTO company_name (
                company_id, name_type, raw_name, normalized_name,
                normalization_version, is_preferred, valid_from,
                introducing_entity_version
            ) VALUES (%s, 'legal', 'Kafka Acme plc', 'kafka acme plc',
                      'normalization-v1', true, %s, 1)
            """,
            (company_id, now),
        )


def event(company_id: UUID, *, event_id: UUID, version: int, now: datetime) -> EventEnvelope:
    return EventEnvelope(
        event_id=event_id,
        aggregate_type="canonical_company",
        aggregate_id=company_id,
        aggregate_version=version,
        event_type="canonical.assignment.created.v1",
        occurred_at=now,
        body=(f'{{"company_id":"{company_id}","entity_version":{version}}}').encode(),
    )


@pytest.mark.asyncio
async def test_real_kafka_duplicate_and_out_of_order_delivery_cannot_regress_projection(
    database_url: str,
) -> None:
    now = datetime.now(UTC)
    company_id = uuid4()
    insert_version_two_company(database_url, company_id, now)
    suffix = uuid4().hex[:10]
    client = AsyncOpenSearch(
        hosts=["http://127.0.0.1:59200"],
        timeout=30,
        max_retries=3,
        retry_on_timeout=True,
    )
    index = OpenSearchProjectionIndex(
        client=client,
        alias=f"company-flow-test-{suffix}",
        index_prefix=f"company-search-v1-flow-test-{suffix}",
        mapping_path=Path("config/search/company-search-v1.json"),
    )
    producer = KafkaEventProducer(client_id=f"flow-producer-{suffix}")
    consumer = KafkaEventConsumer(
        topics=("canonical-events",),
        group_id=f"flow-consumer-{suffix}",
        client_id=f"flow-consumer-{suffix}",
        auto_offset_reset="latest",
    )
    processor = ProjectionEventProcessor(
        projector=CompanyProjector(
            source=PostgresCompanyProjectionSource(database_url),
            state=PostgresProjectionStateStore(database_url),
            projection_name=f"company-search-{suffix}",
            projection_version="company-search-v1",
        ),
        index=index,
        ledger=PostgresProcessedEventLedger(database_url),
        consumer_name=f"company-search-projector-{suffix}",
    )
    duplicate_id = uuid4()

    await consumer.start()
    await producer.start()
    try:
        await consumer.receive_batch(limit=1, timeout_ms=1_000)
        await producer.publish(event(company_id, event_id=duplicate_id, version=2, now=now))
        await producer.publish(event(company_id, event_id=duplicate_id, version=2, now=now))
        await producer.publish(event(company_id, event_id=uuid4(), version=1, now=now))

        matching: list[ConsumedEvent] = []
        async with asyncio.timeout(15):
            while len(matching) < 3:
                consumed = await consumer.receive_batch(limit=10, timeout_ms=2_000)
                matching.extend(
                    item for item in consumed if item.envelope.aggregate_id == company_id
                )
        assert len(matching) == 3
        results = [await processor.process(item.envelope) for item in matching]
        await consumer.commit(tuple(item.position for item in matching))

        assert [result.disposition for result in results] == [
            ProjectionEventDisposition.APPLIED,
            ProjectionEventDisposition.DUPLICATE_EVENT,
            ProjectionEventDisposition.STALE,
        ]
        document = await index.get(company_id)
        assert document is not None
        assert document.entity_version == 2
        assert document.document["preferred_name"] == "Kafka Acme plc"
    finally:
        await producer.stop()
        await consumer.stop()
        for physical_index in await index.list_physical_indexes():
            await client.indices.delete(index=physical_index, params={"ignore_unavailable": "true"})
        await client.close()
