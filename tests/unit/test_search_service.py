import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from company_resolver.modules.authorization import (
    AuthorizedScope,
    Classification,
    Purpose,
)
from company_resolver.modules.query_language import CompiledQuery, QuerySyntaxError
from company_resolver.modules.search import (
    CompanySearchModule,
    SearchCandidate,
    SearchDependencyError,
    SearchEnrichment,
    SearchRequest,
    SearchTimedOut,
)

COMPANY_A = UUID("00000000-0000-0000-0000-000000000001")
COMPANY_B = UUID("00000000-0000-0000-0000-000000000002")
COMPANY_C = UUID("00000000-0000-0000-0000-000000000003")
RANKING_PATH = Path("config/search/ranking-v1.json")
NOW = datetime(2026, 7, 17, 12, tzinfo=UTC)


def scope(*, fields: frozenset[str] | None = None, max_results: int = 20) -> AuthorizedScope:
    return AuthorizedScope(
        actor_id="analyst-1",
        purpose=Purpose("KYC_REVIEW", None),
        residency_partitions=frozenset({"UK"}),
        classification_ceiling=Classification.CONFIDENTIAL,
        allowed_source_systems=frozenset({"kyc"}),
        allowed_search_fields=fields
        or frozenset({"name", "alias", "reg", "lei", "domain", "country", "status"}),
        allowed_related_record_types=frozenset({"account"}),
        max_results=max_results,
        max_relationship_page_size=25,
        dual_control_required=False,
        scope_id="scope-1",
    )


def candidate(
    company_id: UUID,
    *,
    score: float,
    matched_fields: tuple[str, ...],
    entity_version: int = 4,
) -> SearchCandidate:
    return SearchCandidate(
        company_id=company_id,
        entity_version=entity_version,
        projection_version="company-search-v1",
        index_version="company-search-v1-20260717",
        indexed_at=NOW - timedelta(seconds=30),
        engine_score=score,
        matched_fields=matched_fields,
    )


def enrichment(
    company_id: UUID,
    *,
    entity_version: int = 4,
    confidence: float | None = 0.91,
) -> SearchEnrichment:
    return SearchEnrichment(
        company_id=company_id,
        entity_version=entity_version,
        preferred_name=f"Company {company_id.int}",
        jurisdiction="GB",
        legal_form="PLC",
        status="active",
        resolution_confidence=confidence,
        confidence_band="strong",
        updated_at=NOW - timedelta(minutes=5),
    )


class Candidates:
    def __init__(self, values: tuple[SearchCandidate, ...]) -> None:
        self.values = values
        self.calls: list[tuple[object, AuthorizedScope, int]] = []

    async def search(
        self,
        query: CompiledQuery,
        scope: AuthorizedScope,
        *,
        limit: int,
    ) -> tuple[SearchCandidate, ...]:
        self.calls.append((query, scope, limit))
        return self.values[:limit]

    async def ready(self) -> bool:
        return True


class Enrichments:
    def __init__(self, values: Mapping[UUID, SearchEnrichment]) -> None:
        self.values = dict(values)
        self.calls: list[tuple[tuple[UUID, ...], AuthorizedScope]] = []

    async def batch_get(
        self, company_ids: tuple[UUID, ...], scope: AuthorizedScope
    ) -> Mapping[UUID, SearchEnrichment]:
        self.calls.append((company_ids, scope))
        return {
            company_id: self.values[company_id]
            for company_id in company_ids
            if company_id in self.values
        }


def service(
    index: Candidates,
    enrichments: Enrichments,
    *,
    candidate_limit: int = 100,
) -> CompanySearchModule:
    return CompanySearchModule(
        ranking_path=RANKING_PATH,
        index=index,
        enrichment=enrichments,
        candidate_limit=candidate_limit,
        timeout_seconds=1.0,
        monotonic=lambda: 10.0,
        now=lambda: NOW,
    )


@pytest.mark.asyncio
async def test_batches_enrichment_drops_stale_candidates_and_uses_versioned_weights() -> None:
    index = Candidates(
        (
            candidate(COMPANY_A, score=100.0, matched_fields=("preferred_name",)),
            candidate(COMPANY_B, score=1.0, matched_fields=("registration",)),
            candidate(COMPANY_C, score=50.0, matched_fields=("alias",), entity_version=3),
        )
    )
    enrichments = Enrichments(
        {
            COMPANY_A: enrichment(COMPANY_A),
            COMPANY_B: enrichment(COMPANY_B),
            COMPANY_C: enrichment(COMPANY_C, entity_version=4),
        }
    )

    response = await service(index, enrichments).search(SearchRequest("acme", limit=2), scope())

    assert response.ranking_version == "search-ranking-v1"
    assert [result.company_id for result in response.results] == [COMPANY_B, COMPANY_A]
    assert response.results[0].search_score > response.results[1].search_score
    assert response.results[0].resolution_confidence == 0.91
    assert response.results[0].confidence_band == "strong"
    assert response.results[0].freshness_seconds == 30.0
    assert response.results[0].projection_version == "company-search-v1"
    assert response.results[0].index_version == "company-search-v1-20260717"
    assert response.stale_candidate_count == 1
    assert enrichments.calls == [((COMPANY_A, COMPANY_B, COMPANY_C), scope())]
    assert index.calls[0][2] == 10


@pytest.mark.asyncio
async def test_stable_tie_break_uses_company_id() -> None:
    index = Candidates(
        (
            candidate(COMPANY_B, score=1.0, matched_fields=("preferred_name",)),
            candidate(COMPANY_A, score=1.0, matched_fields=("preferred_name",)),
        )
    )
    enrichments = Enrichments(
        {COMPANY_A: enrichment(COMPANY_A), COMPANY_B: enrichment(COMPANY_B)}
    )

    response = await service(index, enrichments).search(SearchRequest("acme", limit=2), scope())

    assert [result.company_id for result in response.results] == [COMPANY_A, COMPANY_B]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["source", "related_type"])
async def test_rejects_fields_the_projection_cannot_securely_represent(field: str) -> None:
    index = Candidates(())
    enrichments = Enrichments({})

    with pytest.raises(QuerySyntaxError, match="not permitted"):
        await service(index, enrichments).search(
            SearchRequest(f"{field}:secret"), scope(fields=frozenset({field, "name"}))
        )

    assert index.calls == []


@pytest.mark.asyncio
async def test_enforces_result_and_candidate_caps() -> None:
    index = Candidates(())
    enrichments = Enrichments({})

    with pytest.raises(ValueError, match="authorized maximum"):
        await service(index, enrichments, candidate_limit=12).search(
            SearchRequest("acme", limit=6), scope(max_results=5)
        )
    with pytest.raises(ValueError, match="configured maximum"):
        await service(index, enrichments, candidate_limit=100).search(
            SearchRequest("acme", limit=51), scope(max_results=100)
        )

    response = await service(index, enrichments, candidate_limit=12).search(
        SearchRequest("acme", limit=5), scope(max_results=5)
    )
    assert response.results == ()
    assert index.calls[-1][2] == 12


@pytest.mark.asyncio
async def test_rejects_negative_only_queries_before_open_search() -> None:
    index = Candidates(())
    enrichments = Enrichments({})

    with pytest.raises(QuerySyntaxError, match="positive clause"):
        await service(index, enrichments).search(SearchRequest("-status:dissolved"), scope())

    assert index.calls == []


@pytest.mark.asyncio
async def test_translates_enrichment_timeout_and_dependency_failure() -> None:
    class SlowEnrichment(Enrichments):
        async def batch_get(
            self, company_ids: tuple[UUID, ...], scope: AuthorizedScope
        ) -> Mapping[UUID, SearchEnrichment]:
            del company_ids, scope
            await asyncio.sleep(0.02)
            return {}

    class FailedEnrichment(Enrichments):
        async def batch_get(
            self, company_ids: tuple[UUID, ...], scope: AuthorizedScope
        ) -> Mapping[UUID, SearchEnrichment]:
            del company_ids, scope
            raise OSError("postgres unavailable")

    index = Candidates((candidate(COMPANY_A, score=1.0, matched_fields=("alias",)),))
    timed = CompanySearchModule(
        ranking_path=RANKING_PATH,
        index=index,
        enrichment=SlowEnrichment({}),
        timeout_seconds=0.001,
        monotonic=lambda: 10.0,
        now=lambda: NOW,
    )
    with pytest.raises(SearchTimedOut):
        await timed.search(SearchRequest("acme"), scope())

    failed = service(index, FailedEnrichment({}))
    with pytest.raises(SearchDependencyError) as raised:
        await failed.search(SearchRequest("acme"), scope())
    assert isinstance(raised.value.__cause__, OSError)
