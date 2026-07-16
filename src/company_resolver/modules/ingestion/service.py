from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

import orjson

from company_resolver.domain.model import Idempotency, SourceRecord
from company_resolver.modules.ingestion.archive import ArchivedObject, RawArchive


class SourceRecorder(Protocol):
    def record_source(self, record: SourceRecord, idempotency: Idempotency) -> SourceRecord: ...


@dataclass(frozen=True, slots=True)
class IngestionCommand:
    source_system: str
    source_native_key: str
    source_version: str
    schema_version: str
    extraction_version: str
    payload: Mapping[str, object]
    source_event_time: datetime | None
    ingested_at: datetime
    data_owner: str
    residency_partition: str
    security_classification: str
    idempotency_key: str
    actor_id: str


@dataclass(frozen=True, slots=True)
class IngestionResult:
    source_record: SourceRecord
    archive: ArchivedObject
    canonical_payload: bytes


class IngestionModule:
    def __init__(self, *, archive: RawArchive, canonical_store: SourceRecorder) -> None:
        self._archive = archive
        self._canonical_store = canonical_store

    def ingest(self, command: IngestionCommand) -> IngestionResult:
        canonical_payload = orjson.dumps(command.payload, option=orjson.OPT_SORT_KEYS)
        payload_hash = sha256(canonical_payload).digest()
        archive = self._archive.put(
            residency_partition=command.residency_partition,
            content_hash=payload_hash,
            content=canonical_payload,
            content_type="application/json",
        )
        source_identity = ":".join(
            (
                command.source_system,
                command.source_native_key,
                command.source_version,
                payload_hash.hex(),
            )
        )
        source_record = SourceRecord(
            source_record_id=uuid5(NAMESPACE_URL, source_identity),
            source_system=command.source_system,
            source_native_key=command.source_native_key,
            source_version=command.source_version,
            schema_version=command.schema_version,
            extraction_version=command.extraction_version,
            payload_hash=payload_hash,
            raw_object_uri=archive.uri,
            raw_object_etag=archive.etag,
            source_event_time=command.source_event_time,
            ingested_at=command.ingested_at,
            data_owner=command.data_owner,
            residency_partition=command.residency_partition,
            security_classification=command.security_classification,
        )
        idempotency = Idempotency(
            key=command.idempotency_key,
            request_hash=self._request_hash(command, payload_hash),
            actor_id=command.actor_id,
        )
        stored_record = self._canonical_store.record_source(source_record, idempotency)
        return IngestionResult(
            source_record=stored_record,
            archive=archive,
            canonical_payload=canonical_payload,
        )

    @staticmethod
    def _request_hash(command: IngestionCommand, payload_hash: bytes) -> bytes:
        document = {
            "source_system": command.source_system,
            "source_native_key": command.source_native_key,
            "source_version": command.source_version,
            "schema_version": command.schema_version,
            "extraction_version": command.extraction_version,
            "payload_hash": payload_hash.hex(),
            "source_event_time": (
                command.source_event_time.isoformat() if command.source_event_time else None
            ),
            "data_owner": command.data_owner,
            "residency_partition": command.residency_partition,
            "security_classification": command.security_classification,
        }
        return sha256(orjson.dumps(document, option=orjson.OPT_SORT_KEYS)).digest()
