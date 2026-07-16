from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from opensearchpy import AsyncOpenSearch

from company_resolver.adapters.opensearch.projection_index import OpenSearchProjectionIndex
from company_resolver.adapters.opensearch.search import OpenSearchCandidateIndex
from company_resolver.modules.authorization import (
    AuthorizedScope,
    Classification,
    Purpose,
)
from company_resolver.modules.query_language import QueryCapabilities, QueryField, SafeQueryLanguage

pytestmark = pytest.mark.integration

COMPANY_ID = UUID("0190f4ad-54a0-7e31-baa2-3f9b606fd8c0")


def scope(
    *,
    residencies: frozenset[str] = frozenset({"UK"}),
    ceiling: Classification = Classification.INTERNAL,
) -> AuthorizedScope:
    return AuthorizedScope(
        actor_id="integration-user",
        purpose=Purpose("KYC_REVIEW", None),
        residency_partitions=residencies,
        classification_ceiling=ceiling,
        allowed_source_systems=frozenset({"kyc"}),
        allowed_search_fields=frozenset(
            {"name", "alias", "reg", "lei", "domain", "country", "address", "status"}
        ),
        allowed_related_record_types=frozenset({"account"}),
        max_results=20,
        max_relationship_page_size=25,
        dual_control_required=False,
        scope_id="integration-scope",
    )


def document(
    company_id: UUID,
    *,
    name: str = "Acme Bank plc",
    aliases: list[str] | None = None,
    transliterations: list[str] | None = None,
    residency: str = "UK",
    classification: str = "INTERNAL",
    status: str = "active",
    retired: bool = False,
) -> dict[str, object]:
    normalized = name.casefold()
    return {
        "company_id": str(company_id),
        "entity_version": 4,
        "projection_version": "company-search-v1",
        "preferred_name": name,
        "preferred_name_normalized": normalized,
        "names": [],
        "aliases_flat": aliases or ["acme rocket"],
        "native_names": [name],
        "transliterated_names": transliterations or ["Akme Bank"],
        "exact_keywords": [str(company_id), normalized],
        "source_systems": ["kyc"],
        "lei_values": ["5493001KJTIIGC8Y1R12"],
        "registration_values": ["01234567"],
        "domain_values": ["acme.example"],
        "identifiers": [],
        "domains": [],
        "addresses": [],
        "countries": ["GB"],
        "cities": ["london"],
        "postal_codes": ["ec1a1bb"],
        "address_search": ["1 bank street london ec1a 1bb"],
        "jurisdiction_code": "GB",
        "legal_form": "PLC",
        "status": status,
        "incorporated_on": None,
        "dissolved_on": None,
        "security_tags": [classification],
        "residency_partition": residency,
        "relationship_counts": [],
        "identity_confidence": {
            "assignment_count": 1,
            "bands": {"strong": 1},
            "probability_min": 0.91,
            "probability_max": 0.91,
            "probability_average": 0.91,
        },
        "retired": retired,
        "merged_into_company_id": None,
        "updated_at": "2026-07-17T10:00:00Z",
        "indexed_at": "2026-07-17T10:00:01Z",
        "content_hash": uuid4().hex,
    }


@pytest.fixture
async def search_index() -> AsyncIterator[
    tuple[OpenSearchCandidateIndex, OpenSearchProjectionIndex, str]
]:
    suffix = uuid4().hex[:10]
    client = AsyncOpenSearch(
        hosts=["http://127.0.0.1:59200"],
        timeout=30,
        max_retries=3,
        retry_on_timeout=True,
    )
    projection = OpenSearchProjectionIndex(
        client=client,
        alias=f"company-search-read-test-{suffix}",
        index_prefix=f"company-search-read-v1-test-{suffix}",
        mapping_path=Path("config/search/company-search-v1.json"),
    )
    physical_index = await projection.create_physical_index(suffix="search")
    await projection.swap_alias(physical_index)
    adapter = OpenSearchCandidateIndex(
        client=client,
        alias=f"company-search-read-test-{suffix}",
        timeout_ms=1500,
        max_candidates=25,
    )
    try:
        yield adapter, projection, physical_index
    finally:
        for index_name in await projection.list_physical_indexes():
            await client.indices.delete(index=index_name, params={"ignore_unavailable": "true"})
        await client.close()


def compile_query(raw: str):
    return SafeQueryLanguage().compile(
        raw,
        QueryCapabilities(
            allowed_fields=frozenset(QueryField) - {QueryField.SOURCE, QueryField.RELATED_TYPE},
            max_query_length=512,
            max_clauses=16,
            max_fuzzy_clauses=2,
            minimum_fuzzy_term_length=5,
            max_results=20,
            max_candidates=25,
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_query", "matched_field"),
    [
        (str(COMPANY_ID), "company_id"),
        ("lei:5493001KJTIIGC8Y1R12", "lei"),
        ("reg:01234567", "registration"),
        ("domain:acme.example", "domain"),
        ('name:"acme bank"', "preferred_name"),
        ("alias:rocket", "alias"),
        ("acmee", "preferred_name"),
        ('name:"Akme Bank"', "transliteration"),
    ],
)
async def test_real_opensearch_exact_and_lexical_retrieval(
    search_index: tuple[OpenSearchCandidateIndex, OpenSearchProjectionIndex, str],
    raw_query: str,
    matched_field: str,
) -> None:
    adapter, projection, physical_index = search_index
    await projection.put(
        physical_index,
        company_id=COMPANY_ID,
        entity_version=4,
        document=document(COMPANY_ID),
    )

    candidates = await adapter.search(compile_query(raw_query), scope(), limit=10)

    assert candidates[0].company_id == COMPANY_ID
    assert matched_field in candidates[0].matched_fields
    assert candidates[0].projection_version == "company-search-v1"
    assert candidates[0].index_version == physical_index
    assert candidates[0].indexed_at == datetime(2026, 7, 17, 10, 0, 1, tzinfo=UTC)


@pytest.mark.asyncio
async def test_real_opensearch_enforces_security_filters_and_negative_clauses(
    search_index: tuple[OpenSearchCandidateIndex, OpenSearchProjectionIndex, str],
) -> None:
    adapter, projection, physical_index = search_index
    visible = COMPANY_ID
    eu_company = uuid4()
    restricted_company = uuid4()
    retired_company = uuid4()
    dissolved_company = uuid4()
    hidden = (
        (eu_company, document(eu_company, residency="EU")),
        (
            restricted_company,
            document(restricted_company, classification="RESTRICTED"),
        ),
        (retired_company, document(retired_company, retired=True)),
        (dissolved_company, document(dissolved_company, status="dissolved")),
    )
    await projection.put(
        physical_index,
        company_id=visible,
        entity_version=4,
        document=document(visible),
        refresh=False,
    )
    for company_id, hidden_document in hidden:
        await projection.put(
            physical_index,
            company_id=company_id,
            entity_version=4,
            document=hidden_document,
            refresh=False,
        )
    await projection.refresh(physical_index)

    candidates = await adapter.search(
        compile_query("name:acme country:GB -status:dissolved"), scope(), limit=10
    )

    assert [candidate.company_id for candidate in candidates] == [visible]


@pytest.mark.asyncio
async def test_real_opensearch_enforces_adapter_candidate_cap(
    search_index: tuple[OpenSearchCandidateIndex, OpenSearchProjectionIndex, str],
) -> None:
    adapter, _, _ = search_index

    with pytest.raises(ValueError, match="candidate limit"):
        await adapter.search(compile_query("acme"), scope(), limit=26)
