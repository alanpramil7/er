from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from company_resolver.modules.projection.interfaces import (
    CompanyProjectionSource,
    CompanyProjectionStateStore,
)
from company_resolver.modules.projection.model import CompanyProjection, build_company_projection
from company_resolver.modules.projection.state import ProjectionState


class IndexedProjectionView(Protocol):
    @property
    def company_id(self) -> UUID: ...

    @property
    def entity_version(self) -> int: ...

    @property
    def projection_version(self) -> str: ...

    @property
    def content_hash(self) -> str: ...

    @property
    def physical_index(self) -> str: ...


class AliasSwapView(Protocol):
    @property
    def current_index(self) -> str: ...

    @property
    def previous_indexes(self) -> tuple[str, ...]: ...


class RebuildableProjectionIndex(Protocol):
    async def ensure_initial_index(self) -> str: ...

    async def create_physical_index(self, *, suffix: str | None = None) -> str: ...

    async def put(
        self,
        physical_index: str,
        *,
        company_id: UUID,
        entity_version: int,
        document: Mapping[str, object],
        refresh: bool = True,
    ) -> None: ...

    async def repair(
        self,
        physical_index: str,
        *,
        company_id: UUID,
        entity_version: int,
        document: Mapping[str, object],
    ) -> None: ...

    async def get(
        self, company_id: UUID, *, index: str | None = None
    ) -> IndexedProjectionView | None: ...

    async def count(self, *, index: str | None = None) -> int: ...

    async def scan_metadata(
        self, *, index: str | None = None
    ) -> tuple[IndexedProjectionView, ...]: ...

    async def refresh(self, physical_index: str) -> None: ...

    async def swap_alias(self, physical_index: str) -> AliasSwapView: ...


@dataclass(frozen=True, slots=True)
class OutboxBacklog:
    pending_count: int
    overdue_count: int
    oldest_occurred_at: datetime | None

    def __post_init__(self) -> None:
        if self.pending_count < 0 or self.overdue_count < 0:
            raise ValueError("outbox backlog counts cannot be negative")
        if self.overdue_count > self.pending_count:
            raise ValueError("overdue outbox count cannot exceed pending count")
        if self.oldest_occurred_at is not None and (
            self.oldest_occurred_at.tzinfo is None
            or self.oldest_occurred_at.utcoffset() is None
        ):
            raise ValueError("oldest outbox event time must be timezone-aware")


@dataclass(frozen=True, slots=True)
class OrphanRelationshipCounts:
    company_relationships: int
    related_record_links: int

    def __post_init__(self) -> None:
        if self.company_relationships < 0 or self.related_record_links < 0:
            raise ValueError("orphan relationship counts cannot be negative")

    @property
    def total(self) -> int:
        return self.company_relationships + self.related_record_links


class ProjectionCatalog(Protocol):
    def company_ids(self) -> tuple[UUID, ...]: ...

    def outbox_backlog(self, *, overdue_before: datetime) -> OutboxBacklog: ...

    def orphan_relationships(self) -> OrphanRelationshipCounts: ...


class ProjectionVerificationError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ProjectionRebuildResult:
    physical_index: str
    previous_indexes: tuple[str, ...]
    document_count: int
    projection_version: str


@dataclass(frozen=True, slots=True)
class ProjectionReconciliationReport:
    checked_companies: int
    missing_documents: tuple[UUID, ...]
    stale_documents: tuple[UUID, ...]
    hash_divergent_documents: tuple[UUID, ...]
    missing_projection_states: tuple[UUID, ...]
    stale_projection_states: tuple[UUID, ...]
    hash_divergent_projection_states: tuple[UUID, ...]
    repaired: tuple[UUID, ...]
    outbox: OutboxBacklog
    orphan_relationships: OrphanRelationshipCounts

    @property
    def healthy(self) -> bool:
        return not any(
            (
                self.missing_documents,
                self.stale_documents,
                self.hash_divergent_documents,
                self.missing_projection_states,
                self.stale_projection_states,
                self.hash_divergent_projection_states,
            )
        ) and self.outbox.overdue_count == 0 and self.orphan_relationships.total == 0


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ProjectionRebuilder:
    """Builds, verifies, swaps, and retains versioned physical projection indexes."""

    def __init__(
        self,
        *,
        source: CompanyProjectionSource,
        catalog: ProjectionCatalog,
        state: CompanyProjectionStateStore,
        index: RebuildableProjectionIndex,
        projection_name: str,
        projection_version: str,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._source = source
        self._catalog = catalog
        self._state = state
        self._index = index
        self._projection_name = projection_name
        self._projection_version = projection_version
        self._clock = clock

    async def rebuild(self, *, suffix: str | None = None) -> ProjectionRebuildResult:
        company_ids = self._catalog.company_ids()
        indexed_at = self._clock()
        physical_index = await self._index.create_physical_index(suffix=suffix)
        projections = await self._write_all(company_ids, physical_index, indexed_at=indexed_at)
        await self._verify(physical_index, projections)

        swap = await self._index.swap_alias(physical_index)

        # Events published during a rebuild may have targeted the old alias. A final authoritative
        # pass after the atomic alias change converges those changes onto the new physical index.
        projections = await self._write_all(
            company_ids,
            physical_index,
            indexed_at=self._clock(),
        )
        await self._verify(physical_index, projections)
        for projection in projections:
            self._record_state(projection, physical_index)

        return ProjectionRebuildResult(
            physical_index=physical_index,
            previous_indexes=swap.previous_indexes,
            document_count=len(projections),
            projection_version=self._projection_version,
        )

    async def _write_all(
        self,
        company_ids: tuple[UUID, ...],
        physical_index: str,
        *,
        indexed_at: datetime,
    ) -> tuple[CompanyProjection, ...]:
        projections: list[CompanyProjection] = []
        for company_id in company_ids:
            projection = build_company_projection(
                self._source.load(company_id),
                projection_version=self._projection_version,
                indexed_at=indexed_at,
            )
            await self._index.put(
                physical_index,
                company_id=company_id,
                entity_version=projection.entity_version,
                document=projection.document,
                refresh=False,
            )
            projections.append(projection)
        await self._index.refresh(physical_index)
        return tuple(projections)

    async def _verify(
        self,
        physical_index: str,
        projections: tuple[CompanyProjection, ...],
    ) -> None:
        if await self._index.count(index=physical_index) != len(projections):
            raise ProjectionVerificationError("projection rebuild document count does not match")
        indexed = {
            item.company_id: item
            for item in await self._index.scan_metadata(index=physical_index)
        }
        expected_ids = {projection.company_id for projection in projections}
        if set(indexed) != expected_ids:
            raise ProjectionVerificationError("projection rebuild company IDs do not match")
        for projection in projections:
            item = indexed[projection.company_id]
            if (
                item.entity_version != projection.entity_version
                or item.projection_version != projection.projection_version
                or item.content_hash != projection.content_hash.hex()
            ):
                raise ProjectionVerificationError(
                    f"projection rebuild verification failed for {projection.company_id}"
                )

    def _record_state(self, projection: CompanyProjection, physical_index: str) -> None:
        self._state.advance(
            ProjectionState(
                projection_name=self._projection_name,
                company_id=projection.company_id,
                entity_version=projection.entity_version,
                projection_version=projection.projection_version,
                content_hash=projection.content_hash,
                projected_at=projection.indexed_at,
                physical_index=physical_index,
            )
        )


class ProjectionReconciler:
    """Compares authoritative state, projection state, index documents, and event health."""

    def __init__(
        self,
        *,
        source: CompanyProjectionSource,
        catalog: ProjectionCatalog,
        state: CompanyProjectionStateStore,
        index: RebuildableProjectionIndex,
        projection_name: str,
        projection_version: str,
        outbox_max_age: timedelta = timedelta(minutes=15),
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if outbox_max_age <= timedelta(0):
            raise ValueError("outbox maximum age must be positive")
        self._source = source
        self._catalog = catalog
        self._state = state
        self._index = index
        self._projection_name = projection_name
        self._projection_version = projection_version
        self._outbox_max_age = outbox_max_age
        self._clock = clock

    async def reconcile(self, *, repair: bool = False) -> ProjectionReconciliationReport:
        now = self._clock()
        physical_index = await self._index.ensure_initial_index()
        missing_documents: list[UUID] = []
        stale_documents: list[UUID] = []
        divergent_documents: list[UUID] = []
        missing_states: list[UUID] = []
        stale_states: list[UUID] = []
        divergent_states: list[UUID] = []
        repaired: list[UUID] = []
        company_ids = self._catalog.company_ids()

        for company_id in company_ids:
            projection = build_company_projection(
                self._source.load(company_id),
                projection_version=self._projection_version,
                indexed_at=now,
            )
            indexed = await self._index.get(company_id)
            state = self._state.load(self._projection_name, company_id)

            missing_document = indexed is None
            document_problem = False
            if missing_document:
                missing_documents.append(company_id)
                document_problem = True
            elif indexed.entity_version < projection.entity_version:
                stale_documents.append(company_id)
                document_problem = True
            elif (
                indexed.entity_version != projection.entity_version
                or indexed.projection_version != projection.projection_version
                or indexed.content_hash != projection.content_hash.hex()
            ):
                divergent_documents.append(company_id)
                document_problem = True

            state_problem = False
            if state is None:
                missing_states.append(company_id)
                state_problem = True
            elif state.entity_version < projection.entity_version:
                stale_states.append(company_id)
                state_problem = True
            elif (
                state.entity_version != projection.entity_version
                or state.projection_version != projection.projection_version
                or state.content_hash != projection.content_hash
                or state.physical_index != physical_index
            ):
                divergent_states.append(company_id)
                state_problem = True

            if repair and (document_problem or state_problem):
                if document_problem:
                    await self._index.repair(
                        physical_index,
                        company_id=company_id,
                        entity_version=projection.entity_version,
                        document=projection.document,
                    )
                self._state.advance(
                    ProjectionState(
                        projection_name=self._projection_name,
                        company_id=company_id,
                        entity_version=projection.entity_version,
                        projection_version=projection.projection_version,
                        content_hash=projection.content_hash,
                        projected_at=projection.indexed_at,
                        physical_index=physical_index,
                    )
                )
                repaired.append(company_id)

        return ProjectionReconciliationReport(
            checked_companies=len(company_ids),
            missing_documents=tuple(missing_documents),
            stale_documents=tuple(stale_documents),
            hash_divergent_documents=tuple(divergent_documents),
            missing_projection_states=tuple(missing_states),
            stale_projection_states=tuple(stale_states),
            hash_divergent_projection_states=tuple(divergent_states),
            repaired=tuple(repaired),
            outbox=self._catalog.outbox_backlog(
                overdue_before=now - self._outbox_max_age
            ),
            orphan_relationships=self._catalog.orphan_relationships(),
        )
