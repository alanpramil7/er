from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
from opensearchpy import AsyncOpenSearch

from company_resolver.adapters.opensearch.projection_index import (
    OpenSearchProjectionIndex,
    StaleProjectionWrite,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def projection_index() -> AsyncIterator[OpenSearchProjectionIndex]:
    suffix = uuid4().hex[:10]
    client = AsyncOpenSearch(
        hosts=["http://127.0.0.1:59200"],
        timeout=30,
        max_retries=3,
        retry_on_timeout=True,
    )
    index = OpenSearchProjectionIndex(
        client=client,
        alias=f"company-search-test-{suffix}",
        index_prefix=f"company-search-v1-test-{suffix}",
        mapping_path=Path("config/search/company-search-v1.json"),
    )
    try:
        yield index
    finally:
        for physical_index in await index.list_physical_indexes():
            await client.indices.delete(index=physical_index, params={"ignore_unavailable": "true"})
        await client.close()


@pytest.mark.asyncio
async def test_index_mapping_and_external_version_prevent_regression(
    projection_index: OpenSearchProjectionIndex,
) -> None:
    physical_index = await projection_index.create_physical_index(suffix="versioning")
    mapping = await projection_index.mapping(physical_index)
    properties = mapping[physical_index]["mappings"]["properties"]

    assert properties["company_id"]["type"] == "keyword"
    assert "prefix" in properties["preferred_name"]["fields"]
    assert "trigram" in properties["preferred_name"]["fields"]
    assert "native" in properties["preferred_name"]["fields"]
    assert "transliteration" in properties["preferred_name"]["fields"]
    assert properties["content_hash"]["type"] == "keyword"

    company_id = uuid4()
    newer = {
        "company_id": str(company_id),
        "entity_version": 2,
        "projection_version": "company-search-v1",
        "preferred_name": "Acme Bank plc",
        "preferred_name_normalized": "acme bank plc",
        "names": [],
        "aliases_flat": [],
        "native_names": [],
        "transliterated_names": [],
        "exact_keywords": [str(company_id), "acme bank plc"],
        "identifiers": [],
        "domains": [],
        "addresses": [],
        "countries": [],
        "cities": [],
        "postal_codes": [],
        "address_search": [],
        "jurisdiction_code": "GB",
        "legal_form": "PLC",
        "status": "active",
        "incorporated_on": None,
        "dissolved_on": None,
        "security_tags": ["INTERNAL"],
        "residency_partition": "UK",
        "relationship_counts": [],
        "identity_confidence": {
            "assignment_count": 1,
            "bands": {"new": 1},
            "probability_min": None,
            "probability_max": None,
            "probability_average": None,
        },
        "retired": False,
        "merged_into_company_id": None,
        "updated_at": "2026-07-16T10:15:31Z",
        "indexed_at": "2026-07-16T10:15:32Z",
        "content_hash": "abc123",
    }
    await projection_index.put(
        physical_index, company_id=company_id, entity_version=2, document=newer
    )

    with pytest.raises(StaleProjectionWrite):
        await projection_index.put(
            physical_index,
            company_id=company_id,
            entity_version=1,
            document={**newer, "entity_version": 1, "preferred_name": "Stale name"},
        )

    stored = await projection_index.get(company_id, index=physical_index)
    assert stored is not None
    assert stored.entity_version == 2
    assert stored.document["preferred_name"] == "Acme Bank plc"


@pytest.mark.asyncio
async def test_alias_swap_retains_previous_physical_index(
    projection_index: OpenSearchProjectionIndex,
) -> None:
    first = await projection_index.ensure_initial_index()
    second = await projection_index.create_physical_index(suffix="rebuild")

    swap = await projection_index.swap_alias(second)

    assert swap.previous_indexes == (first,)
    assert swap.current_index == second
    assert await projection_index.alias_targets() == (second,)
    assert set(await projection_index.list_physical_indexes()) == {first, second}
