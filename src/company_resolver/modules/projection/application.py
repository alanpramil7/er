from datetime import datetime
from uuid import UUID

from company_resolver.domain.errors import DomainValidationError
from company_resolver.modules.projection.interfaces import (
    CompanyProjectionSource,
    CompanyProjectionStateStore,
)
from company_resolver.modules.projection.model import CompanyProjection, build_company_projection
from company_resolver.modules.projection.state import (
    ProjectionDisposition,
    ProjectionPlan,
    ProjectionState,
    ProjectionStateUpdate,
    classify_projection,
)


class CompanyProjector:
    """Application seam for coalescing versioned events into safe projection work."""

    def __init__(
        self,
        *,
        source: CompanyProjectionSource,
        state: CompanyProjectionStateStore,
        projection_name: str,
        projection_version: str,
    ) -> None:
        if not projection_name.strip() or not projection_version.strip():
            raise DomainValidationError("projection name and version are required")
        self._source = source
        self._state = state
        self._projection_name = projection_name
        self._projection_version = projection_version

    def prepare(
        self,
        company_id: UUID,
        *,
        observed_entity_version: int,
        indexed_at: datetime,
    ) -> ProjectionPlan:
        if observed_entity_version < 1:
            raise DomainValidationError("observed entity version must be positive")
        current = self._state.load(self._projection_name, company_id)
        if current is not None and observed_entity_version < current.entity_version:
            return ProjectionPlan(
                disposition=ProjectionDisposition.STALE,
                projection=None,
            )

        source = self._source.load(company_id)
        if source.entity_version < observed_entity_version:
            return ProjectionPlan(
                disposition=ProjectionDisposition.SOURCE_NOT_READY,
                projection=None,
            )

        projection = build_company_projection(
            source,
            projection_version=self._projection_version,
            indexed_at=indexed_at,
        )
        disposition = classify_projection(
            current,
            entity_version=projection.entity_version,
            projection_version=projection.projection_version,
            content_hash=projection.content_hash,
        )
        return ProjectionPlan(
            disposition=disposition,
            projection=(
                projection
                if disposition in {ProjectionDisposition.APPLY, ProjectionDisposition.REPAIR}
                else None
            ),
        )

    def record_applied(
        self,
        projection: CompanyProjection,
        *,
        physical_index: str | None = None,
    ) -> ProjectionStateUpdate:
        if projection.projection_version != self._projection_version:
            raise DomainValidationError("projection version does not belong to this projector")
        return self._state.advance(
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
