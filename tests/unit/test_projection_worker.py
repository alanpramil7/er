from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from company_resolver.adapters.opensearch.projection_index import AliasSwap, IndexedProjection
from company_resolver.modules.events import (
    ConsumedEvent,
    ConsumerPosition,
    EventEnvelope,
    ProcessedEventRecord,
)
from company_resolver.modules.projection import (
    CompanyProjectionSourceData,
    CompanyProjector,
    ProjectionState,
    ProjectionStateUpdate,
)
from company_resolver.modules.projection.worker import (
    ProjectionEventDisposition,
    ProjectionEventProcessor,
)

NOW = datetime(2026, 7, 17, 12, tzinfo=UTC)
COMPANY_ID = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")


class Source:
    def load(self, company_id: UUID) -> CompanyProjectionSourceData:
        assert company_id == COMPANY_ID
        return CompanyProjectionSourceData(
            company_id=company_id,
            entity_version=2,
            preferred_name="Acme Bank plc",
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


class State:
    def __init__(self) -> None:
        self.value: ProjectionState | None = None

    def load(self, projection_name: str, company_id: UUID) -> ProjectionState | None:
        del projection_name, company_id
        return self.value

    def advance(self, candidate: ProjectionState) -> ProjectionStateUpdate:
        from company_resolver.modules.projection import ProjectionDisposition

        self.value = candidate
        return ProjectionStateUpdate(ProjectionDisposition.APPLY, candidate)


class Ledger:
    def __init__(self) -> None:
        self.events: dict[UUID, ProcessedEventRecord] = {}

    def already_processed(self, *, consumer_name: str, event_id: UUID) -> bool:
        del consumer_name
        return event_id in self.events

    def record_processed(self, event: ProcessedEventRecord) -> bool:
        if event.event_id in self.events:
            return False
        self.events[event.event_id] = event
        return True


class Index:
    def __init__(self) -> None:
        self.document: IndexedProjection | None = None

    async def ensure_initial_index(self) -> str:
        return "company-search-v1-initial"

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
        assert physical_index == "company-search-v1-initial"
        if self.document is not None and entity_version < self.document.entity_version:
            raise RuntimeError("stale write")
        self.document = IndexedProjection(
            company_id=company_id,
            entity_version=entity_version,
            projection_version=str(document["projection_version"]),
            content_hash=str(document["content_hash"]),
            document=document,
            physical_index=physical_index,
        )

    async def get(self, company_id: UUID, *, index: str | None = None):  # type: ignore[no-untyped-def]
        del company_id, index
        return self.document

    async def create_physical_index(self, *, suffix: str | None = None) -> str:
        del suffix
        return "unused"

    async def count(self, *, index: str | None = None) -> int:
        del index
        return int(self.document is not None)

    async def scan_metadata(self, *, index: str | None = None):  # type: ignore[no-untyped-def]
        del index
        return () if self.document is None else (self.document,)

    async def refresh(self, physical_index: str) -> None:
        del physical_index

    async def swap_alias(self, physical_index: str) -> AliasSwap:
        return AliasSwap(physical_index, ())


def event(*, event_id: UUID, version: int) -> EventEnvelope:
    return EventEnvelope(
        event_id=event_id,
        aggregate_type="canonical_company",
        aggregate_id=COMPANY_ID,
        aggregate_version=version,
        event_type="canonical.assignment.created.v1",
        occurred_at=NOW,
        body=(
            f'{{"company_id":"{COMPANY_ID}","entity_version":{version}}}'
        ).encode(),
    )


@pytest.mark.asyncio
async def test_duplicate_and_out_of_order_events_cannot_regress_projection() -> None:
    state = State()
    ledger = Ledger()
    index = Index()
    processor = ProjectionEventProcessor(
        projector=CompanyProjector(
            source=Source(),
            state=state,
            projection_name="company-search",
            projection_version="company-search-v1",
        ),
        index=index,
        ledger=ledger,
        consumer_name="company-search-projector-v1",
    )
    newer_id = uuid4()

    applied = await processor.process(event(event_id=newer_id, version=2))
    duplicate = await processor.process(event(event_id=newer_id, version=2))
    stale = await processor.process(event(event_id=uuid4(), version=1))

    assert applied.disposition is ProjectionEventDisposition.APPLIED
    assert duplicate.disposition is ProjectionEventDisposition.DUPLICATE_EVENT
    assert stale.disposition is ProjectionEventDisposition.STALE
    assert index.document is not None
    assert index.document.entity_version == 2
    assert len(ledger.events) == 2


def consumed(envelope: EventEnvelope) -> ConsumedEvent:
    return ConsumedEvent(
        envelope=envelope,
        position=ConsumerPosition(topic="canonical-events", partition=0, offset=1),
    )
