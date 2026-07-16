from hashlib import sha256

import pytest

from company_resolver.adapters.memory.raw_archive import InMemoryRawArchive
from company_resolver.modules.ingestion.archive import RawArchive

pytestmark = pytest.mark.contract


def assert_raw_archive_contract(archive: RawArchive) -> None:
    content = b'{"legal_name":"Acme Bank plc"}'
    content_hash = sha256(content).digest()

    first = archive.put(
        residency_partition="UK",
        content_hash=content_hash,
        content=content,
        content_type="application/json",
    )
    replay = archive.put(
        residency_partition="UK",
        content_hash=content_hash,
        content=content,
        content_type="application/json",
    )

    assert replay == first
    assert first.uri.startswith("s3://")
    assert first.content_hash == content_hash
    assert archive.read(first) == content


def test_in_memory_raw_archive_satisfies_contract() -> None:
    assert_raw_archive_contract(InMemoryRawArchive(bucket="test-raw"))


def test_archive_rejects_content_that_does_not_match_hash() -> None:
    archive = InMemoryRawArchive(bucket="test-raw")

    with pytest.raises(ValueError, match="content hash"):
        archive.put(
            residency_partition="UK",
            content_hash=sha256(b"other").digest(),
            content=b"content",
            content_type="application/json",
        )
