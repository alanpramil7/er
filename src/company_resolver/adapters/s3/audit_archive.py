# pyright: reportMissingTypeStubs=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false
from hashlib import sha256

import boto3
from botocore.exceptions import ClientError

from company_resolver.modules.audit.archive import AuditArchiveRecord, AuditObject


class S3AuditArchive:
    def __init__(
        self,
        *,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        region_name: str = "us-east-1",
    ) -> None:
        self._bucket = bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region_name,
        )

    def put(self, record: AuditArchiveRecord, content: bytes) -> AuditObject:
        occurred = record.occurred_at
        key = (
            f"v1/year={occurred:%Y}/month={occurred:%m}/day={occurred:%d}/"
            f"{record.audit_event_id}.json"
        )
        digest = sha256(content).hexdigest()
        try:
            response = self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=content,
                ContentType="application/json",
                Metadata={"sha256": digest, "schema-version": "audit-archive-v1"},
                IfNoneMatch="*",
            )
            version_id = response.get("VersionId")
        except ClientError as error:
            code = str(error.response.get("Error", {}).get("Code", ""))
            if code not in {"PreconditionFailed", "412"}:
                raise
            existing = self._client.get_object(Bucket=self._bucket, Key=key)
            existing_content = existing["Body"].read()
            if sha256(existing_content).hexdigest() != digest:
                raise ValueError("audit archive key already contains different bytes") from error
            version_id = existing.get("VersionId")
        return AuditObject(
            uri=f"s3://{self._bucket}/{key}",
            version_id=str(version_id) if version_id is not None else None,
            key=key,
        )
