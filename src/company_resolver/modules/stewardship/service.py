from __future__ import annotations

import base64
import hmac
import json
from collections.abc import Mapping
from hashlib import sha256
from typing import Any, Protocol, cast
from uuid import UUID, uuid4

from company_resolver.domain.errors import DomainValidationError
from company_resolver.domain.model import (
    CompanyIdentifier,
    CompanyProfile,
    IdentifierVerification,
)
from company_resolver.modules.stewardship.errors import (
    ContradictionConflict,
    InvalidPreviewToken,
    PreviewExpired,
)
from company_resolver.modules.stewardship.model import (
    ApplyOperation,
    ApproveOperation,
    AssignmentImpact,
    Contradiction,
    MergeOperation,
    OperationType,
    OperationView,
    PinOperation,
    PreparedOperation,
    PreviewOperation,
    RequestOperation,
    ReverseOperation,
    SplitOperation,
    StewardshipPreview,
    StewardshipResult,
    UnpinOperation,
)


class StewardshipRepository(Protocol):
    def prepare(self, operation_id: UUID, command: PreviewOperation) -> PreparedOperation: ...

    def request(
        self,
        prepared: PreparedOperation,
        *,
        preview_hash: bytes,
        idempotency_key: str,
        request_hash: bytes,
        requested_at: object,
    ) -> OperationView: ...

    def approve(self, command: ApproveOperation) -> OperationView: ...

    def apply(self, command: ApplyOperation) -> StewardshipResult: ...


class StewardshipModule:
    """Preview-token and workflow boundary for governed identity mutations."""

    def __init__(self, repository: StewardshipRepository, *, preview_token_key: bytes) -> None:
        if len(preview_token_key) < 16:
            raise DomainValidationError("preview token key must contain at least 16 bytes")
        self._repository = repository
        self._preview_token_key = preview_token_key

    def preview(self, command: PreviewOperation) -> StewardshipPreview:
        prepared = self._repository.prepare(uuid4(), command)
        token = self._encode(prepared)
        return StewardshipPreview(
            operation_id=prepared.operation_id,
            operation_type=prepared.operation_type,
            expected_versions=prepared.expected_versions,
            affected_source_record_ids=tuple(
                impact.source_record_id for impact in prepared.assignment_impacts
            ),
            contradictions=prepared.contradictions,
            expires_at=prepared.expires_at,
            preview_token=token,
        )

    def request(self, command: RequestOperation) -> OperationView:
        prepared, payload_bytes = self._decode(command.preview_token)
        if prepared.actor_id != command.actor_id:
            raise InvalidPreviewToken("preview token is bound to another requester")
        if command.requested_at > prepared.expires_at:
            raise PreviewExpired("preview expired before the operation was requested")
        if prepared.contradictions:
            raise ContradictionConflict("operation has unresolved hard contradictions")
        return self._repository.request(
            prepared,
            preview_hash=sha256(payload_bytes).digest(),
            idempotency_key=command.idempotency_key,
            request_hash=sha256(command.preview_token.encode()).digest(),
            requested_at=command.requested_at,
        )

    def approve(self, command: ApproveOperation) -> OperationView:
        return self._repository.approve(command)

    def apply(self, command: ApplyOperation) -> StewardshipResult:
        return self._repository.apply(command)

    def _encode(self, prepared: PreparedOperation) -> str:
        payload = self._document(prepared)
        payload_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        signature = hmac.digest(self._preview_token_key, payload_bytes, "sha256")
        return f"{self._b64encode(payload_bytes)}.{self._b64encode(signature)}"

    def _decode(self, token: str) -> tuple[PreparedOperation, bytes]:
        try:
            encoded_payload, encoded_signature = token.split(".", 1)
            payload_bytes = self._b64decode(encoded_payload)
            signature = self._b64decode(encoded_signature)
            expected = hmac.digest(self._preview_token_key, payload_bytes, "sha256")
            if not hmac.compare_digest(signature, expected):
                raise InvalidPreviewToken("preview token signature is invalid")
            raw = json.loads(payload_bytes)
            if not isinstance(raw, dict):
                raise InvalidPreviewToken("preview token payload must be an object")
            document = cast(Mapping[str, Any], raw)
            return self._prepared(document), payload_bytes
        except InvalidPreviewToken:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise InvalidPreviewToken("preview token is malformed") from error

    @staticmethod
    def _document(prepared: PreparedOperation) -> dict[str, object]:
        operation = prepared.operation
        if isinstance(operation, MergeOperation):
            operation_document: dict[str, object] = {
                "survivor_company_id": str(operation.survivor_company_id),
                "merged_company_ids": [str(item) for item in operation.merged_company_ids],
            }
        elif isinstance(operation, SplitOperation):
            operation_document = {
                "source_company_id": str(operation.source_company_id),
                "source_record_ids": [str(item) for item in operation.source_record_ids],
                "new_company_id": str(operation.new_company_id),
                "new_company_profile": StewardshipModule._profile_document(
                    operation.new_company_profile
                ),
            }
        elif isinstance(operation, (PinOperation, UnpinOperation)):
            operation_document = {
                "source_record_id": str(operation.source_record_id),
                "company_id": str(operation.company_id),
            }
        else:
            operation_document = {"original_operation_id": str(operation.original_operation_id)}
        return {
            "operation_id": str(prepared.operation_id),
            "operation_type": prepared.operation_type.value,
            "actor_id": prepared.actor_id,
            "operation": operation_document,
            "reason_code": prepared.reason_code,
            "justification": prepared.justification,
            "dual_control_required": prepared.dual_control_required,
            "expires_at": prepared.expires_at.isoformat(),
            "expected_versions": [
                [str(company_id), version] for company_id, version in prepared.expected_versions
            ],
            "assignment_impacts": [
                {
                    "assignment_id": str(item.assignment_id),
                    "source_record_id": str(item.source_record_id),
                    "from_company_id": str(item.from_company_id),
                    "to_company_id": (
                        str(item.to_company_id) if item.to_company_id is not None else None
                    ),
                }
                for item in prepared.assignment_impacts
            ],
            "contradictions": [
                {"code": item.code, "detail": item.detail} for item in prepared.contradictions
            ],
            "before_state_hash": prepared.before_state_hash.hex(),
            "reverses_operation_id": (
                str(prepared.reverses_operation_id)
                if prepared.reverses_operation_id is not None
                else None
            ),
        }

    @staticmethod
    def _prepared(document: Mapping[str, Any]) -> PreparedOperation:
        operation_type = OperationType(str(document["operation_type"]))
        operation_raw = cast(Mapping[str, Any], document["operation"])
        if operation_type is OperationType.MERGE:
            operation = MergeOperation(
                survivor_company_id=UUID(str(operation_raw["survivor_company_id"])),
                merged_company_ids=tuple(
                    UUID(str(item))
                    for item in cast(list[object], operation_raw["merged_company_ids"])
                ),
            )
        elif operation_type is OperationType.SPLIT:
            operation = SplitOperation(
                source_company_id=UUID(str(operation_raw["source_company_id"])),
                source_record_ids=tuple(
                    UUID(str(item))
                    for item in cast(list[object], operation_raw["source_record_ids"])
                ),
                new_company_profile=StewardshipModule._profile(
                    cast(Mapping[str, Any], operation_raw["new_company_profile"])
                ),
                new_company_id=UUID(str(operation_raw["new_company_id"])),
            )
        elif operation_type is OperationType.PIN:
            operation = PinOperation(
                source_record_id=UUID(str(operation_raw["source_record_id"])),
                company_id=UUID(str(operation_raw["company_id"])),
            )
        elif operation_type is OperationType.UNPIN:
            operation = UnpinOperation(
                source_record_id=UUID(str(operation_raw["source_record_id"])),
                company_id=UUID(str(operation_raw["company_id"])),
            )
        elif operation_type is OperationType.REVERSE:
            operation = ReverseOperation(
                original_operation_id=UUID(str(operation_raw["original_operation_id"]))
            )
        else:
            raise InvalidPreviewToken("unsupported stewardship operation type")
        expected_versions = tuple(
            (UUID(str(item[0])), int(str(item[1])))
            for item in cast(list[list[object]], document["expected_versions"])
        )
        impacts = tuple(
            AssignmentImpact(
                assignment_id=UUID(str(item["assignment_id"])),
                source_record_id=UUID(str(item["source_record_id"])),
                from_company_id=UUID(str(item["from_company_id"])),
                to_company_id=(
                    UUID(str(item["to_company_id"])) if item["to_company_id"] is not None else None
                ),
            )
            for item in cast(list[Mapping[str, Any]], document["assignment_impacts"])
        )
        contradictions = tuple(
            Contradiction(code=str(item["code"]), detail=str(item["detail"]))
            for item in cast(list[Mapping[str, Any]], document["contradictions"])
        )
        reverses_raw = document.get("reverses_operation_id")
        from datetime import datetime

        return PreparedOperation(
            operation_id=UUID(str(document["operation_id"])),
            operation_type=operation_type,
            actor_id=str(document["actor_id"]),
            operation=operation,
            reason_code=str(document["reason_code"]),
            justification=str(document["justification"]),
            dual_control_required=bool(document["dual_control_required"]),
            expires_at=datetime.fromisoformat(str(document["expires_at"])),
            expected_versions=expected_versions,
            assignment_impacts=impacts,
            contradictions=contradictions,
            before_state_hash=bytes.fromhex(str(document["before_state_hash"])),
            reverses_operation_id=(UUID(str(reverses_raw)) if reverses_raw is not None else None),
        )

    @staticmethod
    def _profile_document(profile: CompanyProfile) -> dict[str, object]:
        return {
            "preferred_legal_name": profile.preferred_legal_name,
            "jurisdiction_code": profile.jurisdiction_code,
            "legal_form_code": profile.legal_form_code,
            "lifecycle_status": profile.lifecycle_status,
            "survivorship_ruleset_version": profile.survivorship_ruleset_version,
            "residency_partition": profile.residency_partition,
            "security_classification": profile.security_classification,
            "identifiers": [
                {
                    "identifier_type": item.identifier_type,
                    "normalized_value": item.normalized_value,
                    "raw_value": item.raw_value,
                    "authority": item.authority,
                    "jurisdiction_code": item.jurisdiction_code,
                    "verification_status": item.verification_status.value,
                    "is_authoritative": item.is_authoritative,
                }
                for item in profile.identifiers
            ],
        }

    @staticmethod
    def _profile(document: Mapping[str, Any]) -> CompanyProfile:
        return CompanyProfile(
            preferred_legal_name=str(document["preferred_legal_name"]),
            jurisdiction_code=(
                str(document["jurisdiction_code"])
                if document["jurisdiction_code"] is not None
                else None
            ),
            legal_form_code=(
                str(document["legal_form_code"])
                if document["legal_form_code"] is not None
                else None
            ),
            lifecycle_status=str(document["lifecycle_status"]),
            survivorship_ruleset_version=str(document["survivorship_ruleset_version"]),
            residency_partition=str(document["residency_partition"]),
            security_classification=str(document["security_classification"]),
            identifiers=tuple(
                CompanyIdentifier(
                    identifier_type=str(item["identifier_type"]),
                    normalized_value=str(item["normalized_value"]),
                    raw_value=str(item["raw_value"]),
                    authority=(str(item["authority"]) if item["authority"] is not None else None),
                    jurisdiction_code=(
                        str(item["jurisdiction_code"])
                        if item["jurisdiction_code"] is not None
                        else None
                    ),
                    verification_status=IdentifierVerification(str(item["verification_status"])),
                    is_authoritative=bool(item["is_authoritative"]),
                )
                for item in cast(list[Mapping[str, Any]], document["identifiers"])
            ),
        )

    @staticmethod
    def _b64encode(value: bytes) -> str:
        return base64.urlsafe_b64encode(value).rstrip(b"=").decode()

    @staticmethod
    def _b64decode(value: str) -> bytes:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
