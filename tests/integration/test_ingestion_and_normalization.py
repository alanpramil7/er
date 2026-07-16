from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

import pytest

from company_resolver.adapters.postgres.canonical_store import PostgresCanonicalStore
from company_resolver.adapters.postgres.normalized_attribute_store import (
    PostgresNormalizedAttributeStore,
)
from company_resolver.adapters.s3.raw_archive import S3RawArchive
from company_resolver.domain.errors import IdempotencyConflict
from company_resolver.modules.ingestion.service import IngestionCommand, IngestionModule
from company_resolver.modules.normalization.model import (
    NormalizationContext,
    NormalizationInput,
)
from company_resolver.modules.normalization.service import NormalizationModule

pytestmark = pytest.mark.integration


def minio_archive() -> S3RawArchive:
    return S3RawArchive(
        endpoint_url="http://127.0.0.1:59000",
        access_key="resolver-local",
        secret_key="resolver-local-secret",
        bucket="company-raw",
        region_name="us-east-1",
    )


def ingestion_command(payload: dict[str, object], *, idempotency_key: str) -> IngestionCommand:
    unique_key = f"integration-{uuid4()}"
    return IngestionCommand(
        source_system="integration-registry",
        source_native_key=unique_key,
        source_version="1",
        schema_version="registry-v1",
        extraction_version="extract-v1",
        payload=payload,
        source_event_time=datetime.now(UTC),
        ingested_at=datetime.now(UTC),
        data_owner="integration-test",
        residency_partition="UK",
        security_classification="INTERNAL",
        idempotency_key=idempotency_key,
        actor_id="integration-connector",
    )


def test_real_minio_archive_is_content_addressed_and_verifies_reads() -> None:
    archive = minio_archive()
    content = f'{{"run":"{uuid4()}"}}'.encode()

    archived = archive.put(
        residency_partition="UK",
        content_hash=sha256(content).digest(),
        content=content,
        content_type="application/json",
    )
    replay = archive.put(
        residency_partition="UK",
        content_hash=sha256(content).digest(),
        content=content,
        content_type="application/json",
    )

    assert replay.uri == archived.uri
    assert replay.content_hash == archived.content_hash
    assert archive.read(archived) == content


def test_ingestion_writes_minio_then_postgres_with_idempotency(database_url: str) -> None:
    module = IngestionModule(
        archive=minio_archive(), canonical_store=PostgresCanonicalStore(database_url)
    )
    original_command = ingestion_command(
        {"legal_name": "MinIO Bank plc", "jurisdiction_code": "GB"},
        idempotency_key=f"ingest-{uuid4()}",
    )

    first = module.ingest(original_command)
    replay = module.ingest(original_command)

    assert replay.source_record == first.source_record
    assert minio_archive().read(first.archive) == first.canonical_payload

    changed = replace(
        original_command,
        payload={"legal_name": "Changed Bank plc", "jurisdiction_code": "GB"},
    )
    with pytest.raises(IdempotencyConflict, match="different request"):
        module.ingest(changed)


def test_normalized_attributes_persist_idempotently_in_postgres(database_url: str) -> None:
    payload: dict[str, object] = {
        "legal_name": "Example Bank plc",
        "jurisdiction_code": "GB",
        "identifiers": [
            {
                "type": "registration_number",
                "authority": "companies_house",
                "jurisdiction": "GB",
                "value": "00112233",
                "verified": True,
            }
        ],
        "domains": ["examplebank.co.uk"],
        "phones": ["+44 20 7946 0958"],
    }
    ingest = IngestionModule(
        archive=minio_archive(), canonical_store=PostgresCanonicalStore(database_url)
    ).ingest(ingestion_command(payload, idempotency_key=f"normalize-{uuid4()}"))
    normalized = NormalizationModule.from_config_directory("config/normalization").normalize(
        NormalizationInput(
            source_record_id=ingest.source_record.source_record_id,
            payload=payload,
            observed_at=datetime.now(UTC),
        ),
        NormalizationContext(jurisdiction_code="GB", default_phone_region="GB"),
    )
    store = PostgresNormalizedAttributeStore(database_url)

    inserted = store.persist(normalized)
    replay_inserted = store.persist(normalized)
    loaded = store.attributes_for(ingest.source_record.source_record_id)

    assert inserted == len(normalized.attributes)
    assert replay_inserted == 0
    assert len(loaded) == len(normalized.attributes)
    assert {item.attribute_type for item in loaded} == {
        "name",
        "identifier",
        "domain",
        "phone",
    }
    assert all(item.normalization_version == "normalization-v1" for item in loaded)
