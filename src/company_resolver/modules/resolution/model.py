from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from company_resolver.domain.model import IdentityEvidence, ResolutionPlan
from company_resolver.modules.normalization.model import NormalizedAttribute


class BlockKind(StrEnum):
    EXACT_IDENTIFIER = "exact_identifier"
    EXACT_DOMAIN = "exact_domain"
    NAME_PREFIX_COUNTRY = "normalized_name_prefix_country"
    TOKEN_SORTED_JURISDICTION = "token_sorted_name_jurisdiction"  # noqa: S105
    TRIGRAM_NAME_COUNTRY = "trigram_name_country"
    TRANSLITERATION_COUNTRY = "transliteration_country"
    NAME_POSTAL_PREFIX = "name_postal_prefix"
    NAME_CITY = "name_city"


@dataclass(frozen=True, slots=True)
class CandidateBlock:
    kind: BlockKind
    values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class IdentifierKey:
    identifier_type: str
    authority: str | None
    jurisdiction_code: str | None
    normalized_value: str
    verified: bool
    authoritative: bool

    @property
    def authority_key(self) -> tuple[str, str | None, str | None]:
        return self.identifier_type, self.authority, self.jurisdiction_code


@dataclass(frozen=True, slots=True)
class CandidateCompany:
    company_id: UUID
    entity_version: int
    preferred_legal_name: str
    jurisdiction_code: str | None
    normalized_names: tuple[str, ...]
    token_sorted_names: tuple[str, ...]
    transliterated_names: tuple[str, ...]
    identifiers: tuple[IdentifierKey, ...]
    domains: tuple[str, ...]
    addresses: tuple[str, ...]
    phones: tuple[str, ...]
    cluster_size: int


@dataclass(frozen=True, slots=True)
class RankedCandidate:
    company: CandidateCompany
    probability: float
    total_weight: float
    exact_identity_anchor: bool
    evidence: tuple[IdentityEvidence, ...]
    block_kinds: tuple[BlockKind, ...]
    prohibited_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ResolutionRunContext:
    run_id: UUID
    jurisdiction_code: str | None
    residency_partition: str
    security_classification: str
    decided_at: datetime
    max_candidates: int = 100

    def __post_init__(self) -> None:
        if self.max_candidates < 1:
            raise ValueError("max candidates must be positive")


@dataclass(frozen=True, slots=True)
class ResolutionOutcome:
    plan: ResolutionPlan
    ranked_candidates: tuple[RankedCandidate, ...]
    candidate_limit_reached: bool


@dataclass(frozen=True, slots=True)
class ReviewRecord:
    review_id: UUID
    source_record_id: UUID
    status: str
    reason_code: str
    candidate_company_ids: tuple[UUID, ...]
    created_at: datetime


class NormalizedAttributeReader(Protocol):
    def attributes_for(self, source_record_id: UUID) -> tuple[NormalizedAttribute, ...]: ...


class CandidateIndex(Protocol):
    def lookup(self, block: CandidateBlock, *, limit: int) -> tuple[CandidateCompany, ...]: ...

    def load(self, company_id: UUID) -> CandidateCompany: ...


class ConstraintStore(Protocol):
    def active_pin(self, source_record_id: UUID) -> UUID | None: ...

    def source_cannot_links(self, source_record_id: UUID) -> frozenset[UUID]: ...

    def relationship_prohibition(
        self, source_record_id: UUID, candidate_company_id: UUID
    ) -> str | None: ...


class ReviewStore(Protocol):
    def persist(self, outcome: ResolutionOutcome, context: ResolutionRunContext) -> UUID: ...


@dataclass(frozen=True, slots=True)
class ResolutionConfiguration:
    ruleset_version: str
    model_version: str
    threshold_version: str
    normalization_version: str
    blocking_version: str
    feature_version: str
    block_order: tuple[BlockKind, ...]
    per_block_limit: int
    default_max_candidates: int
    max_cluster_size: int
    prior_log_odds: float
    weights: Mapping[str, float]
    auto_assign_probability: float
    review_probability: float
    reject_probability: float
    new_entity_max_probability: float
