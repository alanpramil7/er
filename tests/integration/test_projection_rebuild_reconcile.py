from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from opensearchpy import AsyncOpenSearch

from company_resolver.adapters.opensearch.projection_index import OpenSearchProjectionIndex
from company_resolver.adapters.postgres.projection import (
    PostgresCompanyProjectionSource,
    PostgresProjectionStateStore,
)
from company_resolver.adapters.postgres.projection_catalog import PostgresProjectionCatalog
from company_resolver.modules.projection.administration import (
    ProjectionRebuilder,
    ProjectionReconciler,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def search_index() -> AsyncIterator[OpenSearchProjectionIndex]:
    suffix = uuid4().hex[:10]
    client = AsyncOpenSearch(
        hosts=["http://127.0.0.1:59200"],
        timeout=30,
        max_retries=3,
        retry_on_timeout=True,
    )
    index = OpenSearchProjectionIndex(
        client=client,
        alias=f"company-rebuild-test-{suffix}",
        index_prefix=f"company-search-v1-rebuild-test-{suffix}",
        mapping_path=Path("config/search/company-search-v1.json"),
    )
    try:
        yield index
    finally:
        for physical_index in await index.list_physical_indexes():
            await client.indices.delete(index=physical_index, params={"ignore_unavailable": "true"})
        await client.close()


def insert_company(database_url: str, company_id: UUID, now: datetime) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO canonical_company (
                company_id, current_entity_version, created_at, updated_at,
                residency_partition, security_classification
            ) VALUES (%s, 1, %s, %s, 'UK', 'INTERNAL')
            """,
            (company_id, now, now),
        )
        connection.execute(
            """
            INSERT INTO canonical_company_version (
                company_id, entity_version, preferred_legal_name, jurisdiction_code,
                legal_form_code, lifecycle_status, survivorship_ruleset_version,
                effective_at, recorded_at, profile_hash
            ) VALUES (%s, 1, 'Acme Bank plc', 'GB', 'PLC', 'active',
                      'survivorship-v1', %s, %s, %s)
            """,
            (company_id, now, now, sha256(b"profile").digest()),
        )
        connection.execute(
            """
            INSERT INTO company_name (
                company_id, name_type, raw_name, normalized_name,
                normalization_version, is_preferred, valid_from,
                introducing_entity_version
            ) VALUES (%s, 'legal', 'Acme Bank plc', 'acme bank plc',
                      'normalization-v1', true, %s, 1)
            """,
            (company_id, now),
        )


@pytest.mark.asyncio
async def test_rebuild_alias_swap_and_reconcile_hash_and_outbox_drift(
    database_url: str,
    search_index: OpenSearchProjectionIndex,
) -> None:
    now = datetime.now(UTC)
    company_id = uuid4()
    insert_company(database_url, company_id, now)
    source = PostgresCompanyProjectionSource(database_url)
    state = PostgresProjectionStateStore(database_url)
    catalog = PostgresProjectionCatalog(database_url)
    rebuilder = ProjectionRebuilder(
        source=source,
        catalog=catalog,
        state=state,
        index=search_index,
        projection_name="company-search",
        projection_version="company-search-v1",
        clock=lambda: now,
    )

    rebuilt = await rebuilder.rebuild(suffix="first")

    assert rebuilt.document_count == 1
    assert await search_index.alias_targets() == (rebuilt.physical_index,)
    document = await search_index.get(company_id)
    assert document is not None
    assert document.document["preferred_name"] == "Acme Bank plc"

    await search_index.put(
        rebuilt.physical_index,
        company_id=company_id,
        entity_version=1,
        document={**document.document, "content_hash": "divergent"},
    )
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "DELETE FROM projection_state WHERE projection_name = 'company-search'"
        )
        connection.execute(
            """
            INSERT INTO outbox_event (
                event_id, aggregate_type, aggregate_id, aggregate_version, event_type,
                payload, occurred_at, available_at
            ) VALUES (%s, 'canonical_company', %s, 1, 'canonical.company.created.v1',
                      '{}'::jsonb, %s, %s)
            """,
            (uuid4(), company_id, now - timedelta(hours=1), now - timedelta(hours=1)),
        )

    reconciler = ProjectionReconciler(
        source=source,
        catalog=catalog,
        state=state,
        index=search_index,
        projection_name="company-search",
        projection_version="company-search-v1",
        outbox_max_age=timedelta(minutes=15),
        clock=lambda: now,
    )
    report = await reconciler.reconcile(repair=True)

    assert report.hash_divergent_documents == (company_id,)
    assert report.missing_projection_states == (company_id,)
    assert report.repaired == (company_id,)
    assert report.outbox.pending_count == 1
    assert report.outbox.overdue_count == 1
    assert report.orphan_relationships.total == 0
    repaired = await search_index.get(company_id)
    assert repaired is not None
    assert repaired.content_hash != "divergent"

    deletion_client = AsyncOpenSearch(hosts=["http://127.0.0.1:59200"])
    try:
        await deletion_client.delete(
            index=rebuilt.physical_index,
            id=str(company_id),
            params={"refresh": "true"},
        )
    finally:
        await deletion_client.close()

    missing_report = await reconciler.reconcile(repair=True)

    assert missing_report.missing_documents == (company_id,)
    restored = await search_index.get(company_id)
    assert restored is not None
    assert restored.entity_version == 1
