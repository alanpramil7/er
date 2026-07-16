import base64
import re
from collections.abc import Callable, Mapping
from hashlib import sha256
from typing import Protocol, cast

import boto3  # pyright: ignore[reportMissingTypeStubs]

from company_resolver.modules.ingestion.archive import ArchivedObject


class _StreamingBody(Protocol):
    def read(self) -> bytes: ...


class _S3Client(Protocol):
    def get_bucket_versioning(self, **kwargs: object) -> Mapping[str, object]: ...

    def put_object(self, **kwargs: object) -> Mapping[str, object]: ...

    def head_object(self, **kwargs: object) -> Mapping[str, object]: ...

    def get_object(self, **kwargs: object) -> Mapping[str, object]: ...


class S3RawArchive:
    """Immutable application-level archive over a versioned S3-compatible bucket."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        region_name: str,
    ) -> None:
        client_factory = cast(Callable[..., object], boto3.client)
        client = client_factory(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region_name,
        )
        self._client = cast(_S3Client, client)
        self._bucket = bucket
        self._versioning_verified = False

    def put(
        self,
        *,
        residency_partition: str,
        content_hash: bytes,
        content: bytes,
        content_type: str,
    ) -> ArchivedObject:
        actual_hash = sha256(content).digest()
        if actual_hash != content_hash:
            raise ValueError("content hash does not match archived content")
        self._require_versioning()
        partition = re.sub(r"[^A-Za-z0-9_-]", "_", residency_partition.strip())
        if not partition:
            raise ValueError("residency partition is required")
        digest = content_hash.hex()
        key = f"raw/{partition}/{digest[:2]}/{digest}.json"
        try:
            response = self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=content,
                ContentType=content_type,
                Metadata={"sha256": digest, "residency": residency_partition},
                ChecksumSHA256=base64.b64encode(content_hash).decode("ascii"),
                IfNoneMatch="*",
            )
        except Exception as error:
            if self._error_code(error) not in {"412", "PreconditionFailed"}:
                raise
            response = self._client.head_object(Bucket=self._bucket, Key=key)
            metadata = cast(Mapping[str, object], response.get("Metadata", {}))
            if metadata.get("sha256") != digest:
                raise ValueError(
                    "content-addressed archive key already contains different bytes"
                ) from error
        return self._reference(key, content_hash, len(content), response)

    def read(self, archived: ArchivedObject) -> bytes:
        request: dict[str, object] = {
            "Bucket": archived.bucket,
            "Key": archived.key,
        }
        if archived.version_id is not None:
            request["VersionId"] = archived.version_id
        response = self._client.get_object(**request)
        body = cast(_StreamingBody, response["Body"])
        content = body.read()
        if sha256(content).digest() != archived.content_hash:
            raise ValueError("archived content failed hash verification")
        return content

    def _require_versioning(self) -> None:
        if self._versioning_verified:
            return
        response = self._client.get_bucket_versioning(Bucket=self._bucket)
        if response.get("Status") != "Enabled":
            raise ValueError("raw archive bucket must have versioning enabled")
        self._versioning_verified = True

    def _reference(
        self,
        key: str,
        content_hash: bytes,
        content_length: int,
        response: Mapping[str, object],
    ) -> ArchivedObject:
        etag = str(response.get("ETag", "")).strip('"')
        version = response.get("VersionId")
        return ArchivedObject(
            uri=f"s3://{self._bucket}/{key}",
            bucket=self._bucket,
            key=key,
            etag=etag,
            content_hash=content_hash,
            content_length=content_length,
            version_id=str(version) if version is not None else None,
        )

    @staticmethod
    def _error_code(error: Exception) -> str:
        response_object = cast(object, getattr(error, "response", None))
        if not isinstance(response_object, Mapping):
            return ""
        response = cast(Mapping[str, object], response_object)
        error_detail_object = response.get("Error", {})
        if not isinstance(error_detail_object, Mapping):
            return ""
        error_detail = cast(Mapping[str, object], error_detail_object)
        return str(error_detail.get("Code", ""))
