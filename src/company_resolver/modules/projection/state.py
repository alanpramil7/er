from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from company_resolver.domain.errors import DomainValidationError
from company_resolver.modules.projection.model import CompanyProjection


class ProjectionDisposition(StrEnum):
    APPLY = "apply"
    REPAIR = "repair"
    DUPLICATE = "duplicate"
    STALE = "stale"
    SOURCE_NOT_READY = "source_not_ready"


@dataclass(frozen=True, slots=True)
class ProjectionState:
    projection_name: str
    company_id: UUID
    entity_version: int
    projection_version: str
    content_hash: bytes
    projected_at: datetime
    physical_index: str | None = None

    def __post_init__(self) -> None:
        if not self.projection_name.strip():
            raise DomainValidationError("projection name is required")
        if self.entity_version < 1:
            raise DomainValidationError("projection state entity version must be positive")
        if not self.projection_version.strip() or not self.content_hash:
            raise DomainValidationError("projection version and content hash are required")
        if self.projected_at.tzinfo is None or self.projected_at.utcoffset() is None:
            raise DomainValidationError("projection state timestamp must be timezone-aware")


@dataclass(frozen=True, slots=True)
class ProjectionStateUpdate:
    disposition: ProjectionDisposition
    state: ProjectionState


@dataclass(frozen=True, slots=True)
class ProjectionPlan:
    disposition: ProjectionDisposition
    projection: CompanyProjection | None


def classify_projection(
    current: ProjectionState | None,
    *,
    entity_version: int,
    projection_version: str,
    content_hash: bytes,
    physical_index: str | None = None,
) -> ProjectionDisposition:
    if current is None or entity_version > current.entity_version:
        return ProjectionDisposition.APPLY
    if entity_version < current.entity_version:
        return ProjectionDisposition.STALE
    if (
        projection_version == current.projection_version
        and content_hash == current.content_hash
    ):
        if physical_index is not None and physical_index != current.physical_index:
            return ProjectionDisposition.REPAIR
        return ProjectionDisposition.DUPLICATE
    return ProjectionDisposition.REPAIR
