from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ArchivedObject:
    uri: str
    bucket: str
    key: str
    etag: str
    content_hash: bytes
    content_length: int
    version_id: str | None = None


class RawArchive(Protocol):
    """Immutable content-addressed archive for raw source evidence."""

    def put(
        self,
        *,
        residency_partition: str,
        content_hash: bytes,
        content: bytes,
        content_type: str,
    ) -> ArchivedObject: ...

    def read(self, archived: ArchivedObject) -> bytes: ...
