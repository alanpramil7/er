import asyncio
from datetime import timedelta

from company_resolver.adapters.kafka import KafkaEventProducer
from company_resolver.adapters.postgres.audit_archive import PostgresAuditArchiveStore
from company_resolver.adapters.postgres.outbox import PostgresOutboxStore
from company_resolver.adapters.s3.audit_archive import S3AuditArchive
from company_resolver.config.settings import get_settings
from company_resolver.modules.audit import AuditArchiveWorker
from company_resolver.modules.events import OutboxPublisher


async def run() -> None:
    settings = get_settings()
    producer = KafkaEventProducer(
        bootstrap_servers=settings.kafka_bootstrap_servers,
        client_id="company-resolver-outbox-publisher",
    )
    audit_producer = KafkaEventProducer(
        bootstrap_servers=settings.kafka_bootstrap_servers,
        client_id="company-resolver-audit-archiver",
    )
    publisher = OutboxPublisher(
        outbox=PostgresOutboxStore(settings.worker_database_url),
        producer=producer,
        lease_duration=timedelta(seconds=settings.outbox_claim_lease_seconds),
    )
    audit_worker = AuditArchiveWorker(
        store=PostgresAuditArchiveStore(
            settings.worker_database_url,
            lease_duration=timedelta(seconds=settings.audit_archive_claim_lease_seconds),
        ),
        archive=S3AuditArchive(
            endpoint_url=settings.s3_endpoint_url,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
            bucket=settings.s3_audit_bucket,
        ),
        producer=audit_producer,
    )
    await producer.start()
    await audit_producer.start()
    try:
        while True:
            outbox_result, audit_result = await asyncio.gather(
                publisher.publish_batch(limit=settings.outbox_batch_size),
                audit_worker.archive_batch(limit=settings.audit_archive_batch_size),
            )
            if outbox_result.claimed == 0 and audit_result.claimed == 0:
                await asyncio.sleep(settings.outbox_poll_interval_seconds)
    finally:
        await audit_producer.stop()
        await producer.stop()


def main() -> None:
    asyncio.run(run())
