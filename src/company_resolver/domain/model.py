from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from company_resolver.domain.errors import DomainValidationError


class DecisionKind(StrEnum):
    CREATE = "create"
    ASSIGN = "assign"
    REVIEW = "review"
    REJECT = "reject"


class EvidenceKind(StrEnum):
    AUTHORITATIVE_IDENTIFIER = "authoritative_identifier"
    AUTHORITATIVE_CROSSWALK = "authoritative_crosswalk"
    BANK_GOLDEN_KEY = "bank_golden_key"
    FUZZY_NAME = "fuzzy_name"
    ADDRESS = "address"
    DOMAIN = "domain"
    PHONE = "phone"
    CONTRADICTION = "contradiction"

    @property
    def is_exact_identity_anchor(self) -> bool:
        return self in {
            EvidenceKind.AUTHORITATIVE_IDENTIFIER,
            EvidenceKind.AUTHORITATIVE_CROSSWALK,
            EvidenceKind.BANK_GOLDEN_KEY,
        }


class IdentifierVerification(StrEnum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class CompanyIdentifier:
    identifier_type: str
    normalized_value: str
    raw_value: str
    authority: str | None
    jurisdiction_code: str | None
    verification_status: IdentifierVerification
    is_authoritative: bool = False

    def __post_init__(self) -> None:
        if not self.identifier_type.strip() or not self.normalized_value.strip():
            raise DomainValidationError("identifier type and normalized value are required")
        if (
            self.is_authoritative
            and self.verification_status is not IdentifierVerification.VERIFIED
        ):
            raise DomainValidationError("authoritative identifiers must be verified")


@dataclass(frozen=True, slots=True)
class CompanyProfile:
    preferred_legal_name: str
    jurisdiction_code: str | None
    legal_form_code: str | None
    lifecycle_status: str
    survivorship_ruleset_version: str
    residency_partition: str
    security_classification: str
    identifiers: tuple[CompanyIdentifier, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        required = {
            "preferred legal name": self.preferred_legal_name,
            "lifecycle status": self.lifecycle_status,
            "survivorship ruleset version": self.survivorship_ruleset_version,
            "residency partition": self.residency_partition,
            "security classification": self.security_classification,
        }
        for label, value in required.items():
            if not value.strip():
                raise DomainValidationError(f"{label} is required")


@dataclass(frozen=True, slots=True)
class SourceRecord:
    source_record_id: UUID
    source_system: str
    source_native_key: str
    source_version: str
    schema_version: str
    extraction_version: str
    payload_hash: bytes
    raw_object_uri: str
    raw_object_etag: str | None
    source_event_time: datetime | None
    ingested_at: datetime
    data_owner: str
    residency_partition: str
    security_classification: str

    def __post_init__(self) -> None:
        required = (
            self.source_system,
            self.source_native_key,
            self.source_version,
            self.schema_version,
            self.extraction_version,
            self.raw_object_uri,
            self.data_owner,
            self.residency_partition,
            self.security_classification,
        )
        if any(not value.strip() for value in required):
            raise DomainValidationError("source record metadata must be non-empty")
        if not self.payload_hash:
            raise DomainValidationError("source record payload hash is required")


@dataclass(frozen=True, slots=True)
class IdentityEvidence:
    kind: EvidenceKind
    feature_name: str
    comparison: str
    explanation: str
    ruleset_version: str
    feature_value: float | None = None
    match_weight: float | None = None
    source_value_hash: bytes | None = None
    candidate_value_hash: bytes | None = None

    def __post_init__(self) -> None:
        if not all(
            value.strip()
            for value in (
                self.feature_name,
                self.comparison,
                self.explanation,
                self.ruleset_version,
            )
        ):
            raise DomainValidationError("identity evidence metadata must be non-empty")


@dataclass(frozen=True, slots=True)
class ResolutionPlan:
    source_record_id: UUID
    decision: DecisionKind
    candidate_company_id: UUID | None
    expected_company_version: int | None
    profile: CompanyProfile | None
    evidence: tuple[IdentityEvidence, ...]
    reason_code: str
    ruleset_version: str
    normalization_version: str
    decided_at: datetime

    def __post_init__(self) -> None:
        if not all(
            value.strip()
            for value in (self.reason_code, self.ruleset_version, self.normalization_version)
        ):
            raise DomainValidationError("resolution plan versions and reason are required")
        if self.decision is DecisionKind.CREATE:
            if self.profile is None:
                raise DomainValidationError("create plan requires a company profile")
            if self.candidate_company_id is not None or self.expected_company_version is not None:
                raise DomainValidationError("create plan cannot target an existing company")
        elif self.decision is DecisionKind.ASSIGN:
            if self.candidate_company_id is None or self.expected_company_version is None:
                raise DomainValidationError(
                    "assign plan requires a candidate company and expected company version"
                )
            if self.expected_company_version < 1:
                raise DomainValidationError("expected company version must be positive")
            if self.profile is not None:
                raise DomainValidationError("assign plan cannot replace the company profile")
            if not any(item.kind.is_exact_identity_anchor for item in self.evidence):
                raise DomainValidationError("automatic assignment requires exact identity evidence")
        else:
            if self.profile is not None or self.expected_company_version is not None:
                raise DomainValidationError("non-mutating plans cannot carry mutation state")


@dataclass(frozen=True, slots=True)
class Idempotency:
    key: str
    request_hash: bytes
    actor_id: str

    def __post_init__(self) -> None:
        if not self.key.strip() or not self.actor_id.strip() or not self.request_hash:
            raise DomainValidationError("idempotency key, request hash, and actor are required")


@dataclass(frozen=True, slots=True)
class CompanySnapshot:
    company_id: UUID
    entity_version: int
    profile: CompanyProfile
    assigned_source_record_ids: tuple[UUID, ...]
    created_at: datetime
    updated_at: datetime
    retired_at: datetime | None = None
    merged_into_company_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class CommitResult:
    company: CompanySnapshot
    decision_id: UUID
    outbox_event_id: UUID
    replayed: bool = False

    def as_replay(self) -> Self:
        return type(self)(
            company=self.company,
            decision_id=self.decision_id,
            outbox_event_id=self.outbox_event_id,
            replayed=True,
        )


@dataclass(frozen=True, slots=True)
class OutboxEvent:
    event_id: UUID
    aggregate_id: UUID
    aggregate_version: int
    event_type: str
    payload: bytes
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class StewardshipOperationRequest:
    operation_id: UUID
    operation_type: str
    requester_actor_id: str
    dual_control_required: bool
    idempotency_key: str
    request_hash: bytes
    reason_code: str
    justification: str
    preview_hash: bytes
    preview_expires_at: datetime
    requested_at: datetime


@dataclass(frozen=True, slots=True)
class StewardshipApproval:
    operation_id: UUID
    approver_actor_id: str
    decision: str
    reason: str
    decided_at: datetime
