from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from company_resolver.modules.authorization import AuthorizedScope
from company_resolver.modules.query_language import CompiledQuery


class SearchError(RuntimeError):
    """Base failure raised by the company-search module."""


class SearchDependencyError(SearchError):
    """A required search dependency could not complete the request."""


class SearchTimedOut(SearchDependencyError):
    """The bounded search deadline expired."""


class SearchUnavailable(SearchDependencyError):
    """The candidate index is unavailable."""


@dataclass(frozen=True, slots=True)
class SearchRequest:
    query: str
    limit: int = 20

    def __post_init__(self) -> None:
        if self.limit < 1:
            raise ValueError("search limit must be positive")


@dataclass(frozen=True, slots=True)
class SearchCandidate:
    company_id: UUID
    entity_version: int
    projection_version: str
    index_version: str
    indexed_at: datetime
    engine_score: float
    matched_fields: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.entity_version < 1:
            raise ValueError("candidate entity version must be positive")
        if not self.projection_version or not self.index_version:
            raise ValueError("candidate projection and index versions are required")
        if self.indexed_at.tzinfo is None or self.indexed_at.utcoffset() is None:
            raise ValueError("candidate indexed_at must be timezone-aware")
        if self.engine_score < 0:
            raise ValueError("candidate engine score cannot be negative")


@dataclass(frozen=True, slots=True)
class SearchEnrichment:
    company_id: UUID
    entity_version: int
    preferred_name: str
    jurisdiction: str | None
    legal_form: str | None
    status: str
    resolution_confidence: float | None
    confidence_band: str
    updated_at: datetime

    def __post_init__(self) -> None:
        if self.entity_version < 1:
            raise ValueError("enrichment entity version must be positive")
        if not self.preferred_name or not self.status or not self.confidence_band:
            raise ValueError("enrichment name, status, and confidence band are required")
        if self.resolution_confidence is not None and not 0 <= self.resolution_confidence <= 1:
            raise ValueError("resolution confidence must be in [0, 1]")
        if self.updated_at.tzinfo is None or self.updated_at.utcoffset() is None:
            raise ValueError("enrichment updated_at must be timezone-aware")


@dataclass(frozen=True, slots=True)
class SearchResult:
    company_id: UUID
    preferred_name: str
    jurisdiction: str | None
    legal_form: str | None
    status: str
    search_score: float
    resolution_confidence: float | None
    confidence_band: str
    matched_fields: tuple[str, ...]
    updated_at: datetime
    indexed_at: datetime
    freshness_seconds: float
    entity_version: int
    projection_version: str
    index_version: str


@dataclass(frozen=True, slots=True)
class SearchResponse:
    normalized_query: str
    query_class: str
    ranking_version: str
    results: tuple[SearchResult, ...]
    candidate_count: int
    stale_candidate_count: int
    candidate_limit_reached: bool
    took_ms: float


class CandidateIndex(Protocol):
    async def search(
        self,
        query: CompiledQuery,
        scope: AuthorizedScope,
        *,
        limit: int,
    ) -> tuple[SearchCandidate, ...]: ...

    async def ready(self) -> bool: ...


class SearchEnrichmentRepository(Protocol):
    async def batch_get(
        self,
        company_ids: tuple[UUID, ...],
        scope: AuthorizedScope,
    ) -> Mapping[UUID, SearchEnrichment]: ...


class CompanySearch(Protocol):
    async def search(self, request: SearchRequest, scope: AuthorizedScope) -> SearchResponse: ...

    async def ready(self) -> bool: ...
