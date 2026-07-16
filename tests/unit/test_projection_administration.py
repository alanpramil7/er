from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from company_resolver.adapters.opensearch.projection_index import AliasSwap, IndexedProjection
from company_resolver.modules.projection.administration import (
    AliasSwapView,
    IndexedProjectionView,
    OrphanRelationshipCounts,
    OutboxBacklog,
    ProjectionRebuilder,
    ProjectionReconciler,
)
from company_resolver.modules.projection.model import CompanyProjectionSourceData
from company_resolver.modules.projection.state import (
    ProjectionDisposition,
    ProjectionState,
    ProjectionStateUpdate,
)

NOW = datetime(2026, 7, 16, 12, 0, tzinfo=UTC)


class Source:
    def __init__(self, rows: dict[UUID, CompanyProjectionSourceData]) -> None:
        self.rows = rows

    def load(self, company_id: UUID) -> CompanyProjectionSourceData:
        return self.rows[company_id]


class Catalog:
    def __init__(self, company_ids: tuple[UUID, ...]) -> None:
        self._company_ids = company_ids
        self.outbox = OutboxBacklog(pending_count=0, overdue_count=0, oldest_occurred_at=None)
        self.orphans = OrphanRelationshipCounts(company_relationships=0, related_record_links=0)

    def company_ids(self) -> tuple[UUID, ...]:
        return self._company_ids

    def outbox_backlog(self, *, overdue_before: datetime) -> OutboxBacklog:
        del overdue_before
        return self.outbox

    def orphan_relationships(self) -> OrphanRelationshipCounts:
        return self.orphans


class StateStore:
    def __init__(self) -> None:
        self.rows: dict[UUID, ProjectionState] = {}

    def load(self, projection_name: str, company_id: UUID) -> ProjectionState | None:
        state = self.rows.get(company_id)
        if state is not None:
            assert state.projection_name == projection_name
        return state

    def advance(self, candidate: ProjectionState) -> ProjectionStateUpdate:
        self.rows[candidate.company_id] = candidate
        return ProjectionStateUpdate(
            disposition=ProjectionDisposition.APPLY,
            state=candidate,
        )


class Index:
    def __init__(self) -> None:
        self.alias = "old-index"
        self.indexes: dict[str, dict[UUID, tuple[int, dict[str, object]]]] = {
            "old-index": {}
        }
        self.sequence = 0

    async def ensure_initial_index(self) -> str:
        return self.alias

    async def create_physical_index(self, *, suffix: str | None = None) -> str:
        self.sequence += 1
        name = f"new-index-{suffix or self.sequence}"
        self.indexes[name] = {}
        return name

    async def put(
        self,
        physical_index: str,
        *,
        company_id: UUID,
        entity_version: int,
        document: Mapping[str, object],
        refresh: bool = True,
    ) -> None:
        del refresh
        current = self.indexes[physical_index].get(company_id)
        if current is not None and entity_version < current[0]:
            raise RuntimeError("stale")
        self.indexes[physical_index][company_id] = (entity_version, dict(document))

    async def repair(
        self,
        physical_index: str,
        *,
        company_id: UUID,
        entity_version: int,
        document: Mapping[str, object],
    ) -> None:
        await self.put(
            physical_index,
            company_id=company_id,
            entity_version=entity_version,
            document=document,
        )

    async def get(
        self, company_id: UUID, *, index: str | None = None
    ) -> IndexedProjectionView | None:
        selected = index or self.alias
        stored = self.indexes[selected].get(company_id)
        if stored is None:
            return None
        entity_version, document = stored
        return IndexedProjection(
            company_id=company_id,
            entity_version=entity_version,
            projection_version=str(document["projection_version"]),
            content_hash=str(document["content_hash"]),
            document=document,
            physical_index=selected,
        )

    async def count(self, *, index: str | None = None) -> int:
        return len(self.indexes[index or self.alias])

    async def scan_metadata(
        self, *, index: str | None = None
    ) -> tuple[IndexedProjectionView, ...]:
        selected = index or self.alias
        rows: list[IndexedProjectionView] = []
        for company_id in sorted(self.indexes[selected], key=str):
            item = await self.get(company_id, index=selected)
            assert item is not None
            rows.append(item)
        return tuple(rows)

    async def refresh(self, physical_index: str) -> None:
        assert physical_index in self.indexes

    async def swap_alias(self, physical_index: str) -> AliasSwapView:
        previous = self.alias
        self.alias = physical_index
        return AliasSwap(current_index=physical_index, previous_indexes=(previous,))


def source(
    company_id: UUID, *, version: int = 1, name: str = "Acme Bank plc"
) -> CompanyProjectionSourceData:
    return CompanyProjectionSourceData(
        company_id=company_id,
        entity_version=version,
        preferred_name=name,
        jurisdiction_code="GB",
        legal_form_code="PLC",
        lifecycle_status="active",
        incorporated_on=None,
        dissolved_on=None,
        retired_at=None,
        merged_into_company_id=None,
        residency_partition="UK",
        security_classification="INTERNAL",
        updated_at=NOW,
    )


@pytest.mark.asyncio
async def test_rebuild_verifies_before_swap_and_retains_previous_index() -> None:
    first_id = uuid4()
    second_id = uuid4()
    sources = Source({first_id: source(first_id), second_id: source(second_id)})
    catalog = Catalog((first_id, second_id))
    state = StateStore()
    index = Index()
    rebuilder = ProjectionRebuilder(
        source=sources,
        catalog=catalog,
        state=state,
        index=index,
        projection_name="company-search",
        projection_version="company-search-v1",
        clock=lambda: NOW,
    )

    result = await rebuilder.rebuild(suffix="rebuild")

    assert result.document_count == 2
    assert result.previous_indexes == ("old-index",)
    assert index.alias == "new-index-rebuild"
    assert "old-index" in index.indexes
    assert set(state.rows) == {first_id, second_id}


@pytest.mark.asyncio
async def test_reconcile_reports_and_repairs_missing_document_and_operational_drift() -> None:
    company_id = uuid4()
    sources = Source({company_id: source(company_id, version=2)})
    catalog = Catalog((company_id,))
    catalog.outbox = OutboxBacklog(
        pending_count=3,
        overdue_count=1,
        oldest_occurred_at=NOW - timedelta(hours=2),
    )
    catalog.orphans = OrphanRelationshipCounts(company_relationships=1, related_record_links=2)
    state = StateStore()
    index = Index()
    reconciler = ProjectionReconciler(
        source=sources,
        catalog=catalog,
        state=state,
        index=index,
        projection_name="company-search",
        projection_version="company-search-v1",
        outbox_max_age=timedelta(minutes=15),
        clock=lambda: NOW,
    )

    report = await reconciler.reconcile(repair=True)

    assert report.missing_documents == (company_id,)
    assert report.missing_projection_states == (company_id,)
    assert report.repaired == (company_id,)
    assert report.outbox.overdue_count == 1
    assert report.orphan_relationships.total == 3
    assert company_id in index.indexes[index.alias]
    assert state.rows[company_id].entity_version == 2
