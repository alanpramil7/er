from collections.abc import Mapping
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from company_resolver.adapters.memory.raw_archive import InMemoryRawArchive
from company_resolver.domain.errors import IdempotencyConflict
from company_resolver.domain.model import Idempotency, SourceRecord
from company_resolver.modules.ingestion.service import IngestionCommand, IngestionModule


class RecordingCanonicalStore:
    def __init__(self, archive: InMemoryRawArchive) -> None:
        self.archive = archive
        self.records: dict[tuple[str, str], tuple[bytes, SourceRecord]] = {}

    def record_source(self, record: SourceRecord, idempotency: Idempotency) -> SourceRecord:
        assert self.archive.contains_uri(record.raw_object_uri)
        key = (idempotency.actor_id, idempotency.key)
        previous = self.records.get(key)
        if previous is not None:
            request_hash, previous_record = previous
            if request_hash != idempotency.request_hash:
                raise IdempotencyConflict("different request")
            return previous_record
        self.records[key] = (idempotency.request_hash, record)
        return record


def command(payload: Mapping[str, object]) -> IngestionCommand:
    return IngestionCommand(
        source_system="registry",
        source_native_key="GB-01234567",
        source_version="1",
        schema_version="registry-v1",
        extraction_version="extract-v1",
        payload=payload,
        source_event_time=datetime(2026, 7, 16, tzinfo=UTC),
        ingested_at=datetime(2026, 7, 16, 12, tzinfo=UTC),
        data_owner="registry-team",
        residency_partition="UK",
        security_classification="INTERNAL",
        idempotency_key="ingest-1",
        actor_id="registry-connector",
    )


def test_ingestion_canonicalizes_payload_and_archives_before_recording() -> None:
    archive = InMemoryRawArchive(bucket="company-raw")
    store = RecordingCanonicalStore(archive)
    module = IngestionModule(archive=archive, canonical_store=store)

    first = module.ingest(command({"country": "GB", "legal_name": "Acme Bank plc"}))
    replay = module.ingest(command({"legal_name": "Acme Bank plc", "country": "GB"}))

    expected = b'{"country":"GB","legal_name":"Acme Bank plc"}'
    assert first.canonical_payload == expected
    assert first.source_record.payload_hash == sha256(expected).digest()
    assert replay.source_record == first.source_record
    assert replay.archive == first.archive


def test_ingestion_rejects_changed_payload_for_same_idempotency_key() -> None:
    archive = InMemoryRawArchive(bucket="company-raw")
    store = RecordingCanonicalStore(archive)
    module = IngestionModule(archive=archive, canonical_store=store)
    module.ingest(command({"legal_name": "Acme Bank plc"}))

    with pytest.raises(IdempotencyConflict, match="different request"):
        module.ingest(command({"legal_name": "Different Company plc"}))
