from datetime import datetime
from typing import Protocol
from uuid import UUID

from company_resolver.modules.projection.model import (
    CompanyProjection,
    CompanyProjectionSourceData,
)
from company_resolver.modules.projection.state import (
    ProjectionPlan,
    ProjectionState,
    ProjectionStateUpdate,
)


class CompanyProjectionSource(Protocol):
    """Loads one coherent authoritative company state for projection."""

    def load(self, company_id: UUID) -> CompanyProjectionSourceData: ...


class CompanyProjectionStateStore(Protocol):
    """Guards the applied projection version and content hash against regression."""

    def load(self, projection_name: str, company_id: UUID) -> ProjectionState | None: ...

    def advance(self, candidate: ProjectionState) -> ProjectionStateUpdate: ...


class CompanyProjectionApplication(Protocol):
    """Prepares deterministic projection work and records a successful application."""

    def prepare(
        self,
        company_id: UUID,
        *,
        observed_entity_version: int,
        indexed_at: datetime,
    ) -> ProjectionPlan: ...

    def record_applied(
        self,
        projection: CompanyProjection,
        *,
        physical_index: str | None = None,
    ) -> ProjectionStateUpdate: ...
