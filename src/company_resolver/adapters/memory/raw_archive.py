import re
from hashlib import sha256

from company_resolver.modules.ingestion.archive import ArchivedObject


class InMemoryRawArchive:
    def __init__(self, *, bucket: str) -> None:
        self._bucket = bucket
        self._objects: dict[str, bytes] = {}
        self._metadata: dict[str, ArchivedObject] = {}

    def put(
        self,
        *,
        residency_partition: str,
        content_hash: bytes,
        content: bytes,
        content_type: str,
    ) -> ArchivedObject:
        del content_type
        actual_hash = sha256(content).digest()
        if actual_hash != content_hash:
            raise ValueError("content hash does not match archived content")
        partition = re.sub(r"[^A-Za-z0-9_-]", "_", residency_partition.strip())
        if not partition:
            raise ValueError("residency partition is required")
        digest = content_hash.hex()
        key = f"raw/{partition}/{digest[:2]}/{digest}.json"
        existing = self._objects.get(key)
        if existing is not None and existing != content:
            raise ValueError("content-addressed archive key already contains different bytes")
        if existing is None:
            self._objects[key] = content
            self._metadata[key] = ArchivedObject(
                uri=f"s3://{self._bucket}/{key}",
                bucket=self._bucket,
                key=key,
                etag=sha256(content).hexdigest(),
                content_hash=content_hash,
                content_length=len(content),
            )
        return self._metadata[key]

    def read(self, archived: ArchivedObject) -> bytes:
        content = self._objects[archived.key]
        if sha256(content).digest() != archived.content_hash:
            raise ValueError("archived content failed hash verification")
        return content

    def contains_uri(self, uri: str) -> bool:
        return any(item.uri == uri for item in self._metadata.values())
