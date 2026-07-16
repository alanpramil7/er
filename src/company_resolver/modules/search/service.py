import asyncio
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import cast
from uuid import UUID

from company_resolver.modules.authorization import AuthorizedScope
from company_resolver.modules.query_language import (
    QueryCapabilities,
    QueryField,
    QuerySyntaxError,
    SafeQueryLanguage,
)
from company_resolver.modules.search.model import (
    CandidateIndex,
    SearchCandidate,
    SearchDependencyError,
    SearchEnrichment,
    SearchEnrichmentRepository,
    SearchRequest,
    SearchResponse,
    SearchResult,
    SearchTimedOut,
)

JsonObject = dict[str, object]
_UNSAFE_PROJECTION_FIELDS = frozenset({QueryField.SOURCE, QueryField.RELATED_TYPE})
_TEXT_FIELDS = frozenset({QueryField.NAME, QueryField.ALIAS})


@dataclass(frozen=True, slots=True)
class _RankingConfiguration:
    version: str
    max_results: int
    max_candidates: int
    candidate_multiplier: int
    engine_score_weight: float
    matched_field_weights: Mapping[str, float]


class CompanySearchModule:
    """Compile, retrieve, enrich, remove stale hits, and rerank behind one interface."""

    def __init__(
        self,
        *,
        index: CandidateIndex,
        enrichment: SearchEnrichmentRepository,
        ranking_path: str | Path = Path("config/search/ranking-v1.json"),
        candidate_limit: int | None = None,
        timeout_seconds: float = 1.5,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("search timeout must be positive")
        ranking = self._load_ranking(ranking_path)
        configured_limit = ranking.max_candidates
        if candidate_limit is not None:
            if candidate_limit < 1:
                raise ValueError("candidate limit must be positive")
            configured_limit = min(configured_limit, candidate_limit)
        self._index = index
        self._enrichment = enrichment
        self._ranking = ranking
        self._candidate_limit = configured_limit
        self._timeout_seconds = timeout_seconds
        self._monotonic = monotonic
        self._now = now
        self._language = SafeQueryLanguage()

    async def search(self, request: SearchRequest, scope: AuthorizedScope) -> SearchResponse:
        if request.limit > scope.max_results:
            raise ValueError("search limit exceeds the authorized maximum")
        if request.limit > self._ranking.max_results:
            raise ValueError("search limit exceeds the configured maximum")
        if not scope.residency_partitions:
            raise ValueError("search requires at least one authorized residency partition")

        capabilities = self._capabilities(scope)
        compiled = self._language.compile(request.query, capabilities)
        if not any(not clause.negated for clause in compiled.clauses):
            raise QuerySyntaxError("search requires at least one positive clause")
        if any(clause.field is None for clause in compiled.clauses) and not (
            capabilities.allowed_fields & _TEXT_FIELDS
        ):
            raise QuerySyntaxError("free-text search is not permitted")

        requested_candidates = min(
            self._candidate_limit,
            max(request.limit, request.limit * self._ranking.candidate_multiplier),
        )
        started = self._monotonic()
        try:
            async with asyncio.timeout(self._timeout_seconds):
                candidates = await self._index.search(
                    compiled,
                    scope,
                    limit=requested_candidates,
                )
                company_ids = tuple(dict.fromkeys(item.company_id for item in candidates))
                details: Mapping[UUID, SearchEnrichment] = (
                    await self._enrichment.batch_get(company_ids, scope)
                    if company_ids
                    else MappingProxyType({})
                )
        except SearchTimedOut:
            raise
        except SearchDependencyError:
            raise
        except TimeoutError as error:
            raise SearchTimedOut("company search timed out") from error
        except Exception as error:
            raise SearchDependencyError("company search dependency failed") from error

        current: list[tuple[SearchCandidate, SearchEnrichment]] = []
        stale_count = 0
        for candidate in candidates:
            detail = details.get(candidate.company_id)
            if detail is None:
                continue
            if detail.entity_version != candidate.entity_version:
                stale_count += 1
                continue
            current.append((candidate, detail))

        maximum_engine_score = max(
            (candidate.engine_score for candidate, _ in current),
            default=0.0,
        )
        current_time = self._now()
        if current_time.tzinfo is None or current_time.utcoffset() is None:
            raise ValueError("search clock must return a timezone-aware datetime")
        engine_scores = {candidate.company_id: candidate.engine_score for candidate, _ in current}
        results = tuple(
            sorted(
                (
                    self._result(candidate, detail, maximum_engine_score, current_time)
                    for candidate, detail in current
                ),
                key=lambda item: (
                    -item.search_score,
                    -engine_scores[item.company_id],
                    str(item.company_id),
                ),
            )[: request.limit]
        )
        return SearchResponse(
            normalized_query=compiled.normalized,
            query_class=compiled.classification.value,
            ranking_version=self._ranking.version,
            results=results,
            candidate_count=len(candidates),
            stale_candidate_count=stale_count,
            candidate_limit_reached=len(candidates) >= requested_candidates,
            took_ms=round((self._monotonic() - started) * 1000, 3),
        )

    async def ready(self) -> bool:
        return await self._index.ready()

    def _capabilities(self, scope: AuthorizedScope) -> QueryCapabilities:
        allowed: set[QueryField] = set()
        for raw_field in scope.allowed_search_fields:
            try:
                allowed.add(QueryField(raw_field))
            except ValueError:
                continue
        allowed.difference_update(_UNSAFE_PROJECTION_FIELDS)
        return QueryCapabilities(
            allowed_fields=frozenset(allowed),
            max_query_length=512,
            max_clauses=16,
            max_fuzzy_clauses=2,
            minimum_fuzzy_term_length=5,
            max_results=min(scope.max_results, self._ranking.max_results),
            max_candidates=self._candidate_limit,
        )

    def _result(
        self,
        candidate: SearchCandidate,
        detail: SearchEnrichment,
        maximum_engine_score: float,
        current_time: datetime,
    ) -> SearchResult:
        normalized_engine_score = (
            candidate.engine_score / maximum_engine_score if maximum_engine_score > 0 else 0.0
        )
        matched_fields = tuple(sorted(set(candidate.matched_fields)))
        matched_weight = sum(
            self._ranking.matched_field_weights.get(field, 0.0)
            for field in matched_fields
        )
        search_score = self._ranking.engine_score_weight * normalized_engine_score + matched_weight
        return SearchResult(
            company_id=detail.company_id,
            preferred_name=detail.preferred_name,
            jurisdiction=detail.jurisdiction,
            legal_form=detail.legal_form,
            status=detail.status,
            search_score=round(search_score, 6),
            resolution_confidence=detail.resolution_confidence,
            confidence_band=detail.confidence_band,
            matched_fields=matched_fields,
            updated_at=detail.updated_at,
            indexed_at=candidate.indexed_at,
            freshness_seconds=round(
                max(
                    0.0,
                    (current_time - candidate.indexed_at).total_seconds(),
                ),
                3,
            ),
            entity_version=detail.entity_version,
            projection_version=candidate.projection_version,
            index_version=candidate.index_version,
        )

    @staticmethod
    def _load_ranking(path: str | Path) -> _RankingConfiguration:
        selected = Path(path)
        if not selected.is_absolute():
            selected = Path(__file__).resolve().parents[4] / selected
        raw = cast(JsonObject, json.loads(selected.read_text(encoding="utf-8")))
        weights = cast(JsonObject, raw.get("weights", {}))
        matched_fields = cast(JsonObject, weights.get("matched_fields", {}))
        configuration = _RankingConfiguration(
            version=str(raw.get("version", "")).strip(),
            max_results=int(cast(int | str, raw.get("max_results", 0))),
            max_candidates=int(cast(int | str, raw.get("max_candidates", 0))),
            candidate_multiplier=int(cast(int | str, raw.get("candidate_multiplier", 0))),
            engine_score_weight=float(cast(float | int | str, weights.get("engine_score", 0.0))),
            matched_field_weights=MappingProxyType(
                {
                    str(name): float(cast(float | int | str, value))
                    for name, value in matched_fields.items()
                }
            ),
        )
        if (
            not configuration.version
            or configuration.max_results < 1
            or configuration.max_candidates < 1
            or configuration.candidate_multiplier < 1
            or configuration.engine_score_weight < 0
            or not configuration.matched_field_weights
            or any(value < 0 for value in configuration.matched_field_weights.values())
        ):
            raise ValueError("search ranking configuration is invalid")
        return configuration
