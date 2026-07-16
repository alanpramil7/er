from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from company_resolver.domain.errors import DomainValidationError
from company_resolver.domain.model import CompanyProfile


class OperationType(StrEnum):
    MERGE = "merge"
    SPLIT = "split"
    PIN = "pin"
    UNPIN = "unpin"
    REVERSE = "reverse"


class OperationStatus(StrEnum):
    REQUESTED = "requested"
    APPROVED = "approved"
    REJECTED = "rejected"
    APPLIED = "applied"
    EXPIRED = "expired"
    REVERSED = "reversed"


class ApprovalDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


@dataclass(frozen=True, slots=True)
class MergeOperation:
    survivor_company_id: UUID
    merged_company_ids: tuple[UUID, ...]

    def __post_init__(self) -> None:
        if not self.merged_company_ids:
            raise DomainValidationError("merge requires at least one merged company")
        if self.survivor_company_id in self.merged_company_ids:
            raise DomainValidationError("merge survivor cannot also be a merged company")
        if len(set(self.merged_company_ids)) != len(self.merged_company_ids):
            raise DomainValidationError("merge company targets must be unique")


@dataclass(frozen=True, slots=True)
class SplitOperation:
    source_company_id: UUID
    source_record_ids: tuple[UUID, ...]
    new_company_profile: CompanyProfile
    new_company_id: UUID | None = None

    def __post_init__(self) -> None:
        if not self.source_record_ids:
            raise DomainValidationError("split requires at least one source record")
        if len(set(self.source_record_ids)) != len(self.source_record_ids):
            raise DomainValidationError("split source records must be unique")
        if self.new_company_id == self.source_company_id:
            raise DomainValidationError("split must create a distinct company")


@dataclass(frozen=True, slots=True)
class PinOperation:
    source_record_id: UUID
    company_id: UUID


@dataclass(frozen=True, slots=True)
class UnpinOperation:
    source_record_id: UUID
    company_id: UUID


@dataclass(frozen=True, slots=True)
class ReverseOperation:
    original_operation_id: UUID


Operation = MergeOperation | SplitOperation | PinOperation | UnpinOperation | ReverseOperation


@dataclass(frozen=True, slots=True)
class PreviewOperation:
    actor_id: str
    operation: Operation
    reason_code: str
    justification: str
    dual_control_required: bool
    expires_at: datetime

    def __post_init__(self) -> None:
        if (
            not self.actor_id.strip()
            or not self.reason_code.strip()
            or not self.justification.strip()
        ):
            raise DomainValidationError("preview actor, reason, and justification are required")
        if self.expires_at.tzinfo is None:
            raise DomainValidationError("preview expiry must be timezone-aware")


@dataclass(frozen=True, slots=True)
class AssignmentImpact:
    assignment_id: UUID
    source_record_id: UUID
    from_company_id: UUID
    to_company_id: UUID | None


@dataclass(frozen=True, slots=True)
class Contradiction:
    code: str
    detail: str


@dataclass(frozen=True, slots=True)
class PreparedOperation:
    operation_id: UUID
    operation_type: OperationType
    actor_id: str
    operation: Operation
    reason_code: str
    justification: str
    dual_control_required: bool
    expires_at: datetime
    expected_versions: tuple[tuple[UUID, int], ...]
    assignment_impacts: tuple[AssignmentImpact, ...]
    contradictions: tuple[Contradiction, ...]
    before_state_hash: bytes
    reverses_operation_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class StewardshipPreview:
    operation_id: UUID
    operation_type: OperationType
    expected_versions: tuple[tuple[UUID, int], ...]
    affected_source_record_ids: tuple[UUID, ...]
    contradictions: tuple[Contradiction, ...]
    expires_at: datetime
    preview_token: str


@dataclass(frozen=True, slots=True)
class RequestOperation:
    actor_id: str
    preview_token: str
    idempotency_key: str
    requested_at: datetime

    def __post_init__(self) -> None:
        if (
            not self.actor_id.strip()
            or not self.preview_token.strip()
            or not self.idempotency_key.strip()
        ):
            raise DomainValidationError(
                "request actor, preview token, and idempotency key are required"
            )
        if self.requested_at.tzinfo is None:
            raise DomainValidationError("request time must be timezone-aware")


@dataclass(frozen=True, slots=True)
class ApproveOperation:
    operation_id: UUID
    actor_id: str
    decision: ApprovalDecision
    reason: str
    decided_at: datetime

    def __post_init__(self) -> None:
        if not self.actor_id.strip() or not self.reason.strip():
            raise DomainValidationError("approval actor and reason are required")
        if self.decided_at.tzinfo is None:
            raise DomainValidationError("approval time must be timezone-aware")


@dataclass(frozen=True, slots=True)
class ApplyOperation:
    operation_id: UUID
    actor_id: str
    applied_at: datetime

    def __post_init__(self) -> None:
        if not self.actor_id.strip():
            raise DomainValidationError("application actor is required")
        if self.applied_at.tzinfo is None:
            raise DomainValidationError("application time must be timezone-aware")


@dataclass(frozen=True, slots=True)
class OperationView:
    operation_id: UUID
    operation_type: OperationType
    status: OperationStatus
    requester_actor_id: str
    dual_control_required: bool
    expected_versions: tuple[tuple[UUID, int], ...]
    requested_at: datetime
    reverses_operation_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class StewardshipResult:
    operation_id: UUID
    operation_type: OperationType
    status: OperationStatus
    affected_company_ids: tuple[UUID, ...]
    outbox_event_ids: tuple[UUID, ...]
    replayed: bool = False
