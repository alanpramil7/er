import asyncio

from opensearchpy import AsyncOpenSearch

from company_resolver.adapters.kafka import KafkaEventConsumer
from company_resolver.adapters.opensearch.projection_index import OpenSearchProjectionIndex
from company_resolver.adapters.postgres.outbox import (
    PostgresConsumerCheckpointStore,
    PostgresDeadLetterStore,
    PostgresProcessedEventLedger,
)
from company_resolver.adapters.postgres.projection import (
    PostgresCompanyProjectionSource,
    PostgresProjectionStateStore,
)
from company_resolver.config.settings import get_settings
from company_resolver.modules.projection import CompanyProjector
from company_resolver.modules.projection.worker import (
    ProjectionConsumerWorker,
    ProjectionEventProcessor,
)


async def run() -> None:
    settings = get_settings()
    client = AsyncOpenSearch(
        hosts=[settings.opensearch_url],
        timeout=30,
        max_retries=3,
        retry_on_timeout=True,
    )
    index = OpenSearchProjectionIndex(
        client=client,
        alias=settings.opensearch_index_alias,
        index_prefix=settings.opensearch_index_prefix,
        mapping_path=settings.opensearch_mapping_path,
    )
    consumer = KafkaEventConsumer(
        topics=(settings.kafka_canonical_topic,),
        group_id=settings.kafka_projector_group,
        bootstrap_servers=settings.kafka_bootstrap_servers,
        client_id="company-search-projector",
    )
    processor = ProjectionEventProcessor(
        projector=CompanyProjector(
            source=PostgresCompanyProjectionSource(settings.projector_database_url),
            state=PostgresProjectionStateStore(settings.projector_database_url),
            projection_name=settings.projection_name,
            projection_version=settings.projection_version,
        ),
        index=index,
        ledger=PostgresProcessedEventLedger(settings.projector_database_url),
        consumer_name=settings.kafka_projector_group,
    )
    worker = ProjectionConsumerWorker(
        consumer=consumer,
        processor=processor,
        checkpoints=PostgresConsumerCheckpointStore(settings.projector_database_url),
        dead_letters=PostgresDeadLetterStore(settings.projector_database_url),
        consumer_name=settings.kafka_projector_group,
    )

    await consumer.start()
    try:
        while True:
            await worker.run_once(limit=settings.projection_batch_size)
    finally:
        await consumer.stop()
        await client.close()


def main() -> None:
    asyncio.run(run())
