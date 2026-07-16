from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from company_resolver.modules.authorization import AuthorizedScope


@dataclass(frozen=True, slots=True)
class NameValue:
    name_type: str
    raw_name: str
    normalized_name: str
    preferred: bool
    language_code: str | None
    script_code: str | None


@dataclass(frozen=True, slots=True)
class IdentifierValue:
    identifier_type: str
    raw_value: str
    normalized_value: str
    authority: str | None
    jurisdiction_code: str | None
    verification_status: str
    authoritative: bool


@dataclass(frozen=True, slots=True)
class CompanyDetail:
    company_id: UUID
    entity_version: int
    preferred_legal_name: str
    jurisdiction_code: str | None
    legal_form_code: str | None
    lifecycle_status: str
    residency_partition: str
    security_classification: str
    names: tuple[NameValue, ...]
    identifiers: tuple[IdentifierValue, ...]
    domains: tuple[str, ...]
    addresses: tuple[str, ...]
    resolution_confidence_band: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class SourceRecordSummary:
    source_record_id: UUID
    source_system: str
    source_native_key: str
    source_version: str
    assignment_status: str
    ingested_at: datetime


@dataclass(frozen=True, slots=True)
class DecisionSummary:
    decision_id: UUID
    decision: str
    confidence_band: str
    decision_origin: str
    ruleset_version: str
    model_version: str | None
    threshold_version: str
    reason_code: str
    created_at: datetime


class CompanyProfileReader(Protocol):
    def get(self, company_id: UUID, scope: AuthorizedScope) -> CompanyDetail | None: ...

    def source_records(
        self, company_id: UUID, scope: AuthorizedScope, *, limit: int = 50
    ) -> tuple[SourceRecordSummary, ...]: ...

    def decision_history(
        self, company_id: UUID, scope: AuthorizedScope, *, limit: int = 100
    ) -> tuple[DecisionSummary, ...]: ...
