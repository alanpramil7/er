from datetime import UTC, datetime
from uuid import UUID

from company_resolver.modules.projection.state import (
    ProjectionDisposition,
    ProjectionState,
    classify_projection,
)


def test_equal_projection_in_new_physical_index_is_repaired() -> None:
    current = ProjectionState(
        projection_name="company-search",
        company_id=UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"),
        entity_version=2,
        projection_version="company-search-v1",
        content_hash=b"same",
        projected_at=datetime(2026, 1, 1, tzinfo=UTC),
        physical_index="company-search-v1-old",
    )

    disposition = classify_projection(
        current,
        entity_version=2,
        projection_version="company-search-v1",
        content_hash=b"same",
        physical_index="company-search-v1-new",
    )

    assert disposition is ProjectionDisposition.REPAIR
