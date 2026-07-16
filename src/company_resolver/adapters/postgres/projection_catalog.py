from datetime import datetime
from typing import Any, cast
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row

from company_resolver.modules.projection.administration import (
    OrphanRelationshipCounts,
    OutboxBacklog,
)

Row = dict[str, Any]


class PostgresProjectionCatalog:
    """Supplies rebuild membership and cross-plane reconciliation diagnostics."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def company_ids(self) -> tuple[UUID, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT company_id FROM canonical_company ORDER BY company_id"
            ).fetchall()
        return tuple(cast(UUID, row["company_id"]) for row in rows)

    def outbox_backlog(self, *, overdue_before: datetime) -> OutboxBacklog:
        if overdue_before.tzinfo is None or overdue_before.utcoffset() is None:
            raise ValueError("outbox overdue threshold must be timezone-aware")
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT count(*)::bigint AS pending_count,
                       count(*) FILTER (WHERE occurred_at < %s)::bigint AS overdue_count,
                       min(occurred_at) AS oldest_occurred_at
                FROM outbox_event
                WHERE published_at IS NULL
                """,
                (overdue_before,),
            ).fetchone()
        if row is None:
            raise RuntimeError("outbox backlog query returned no aggregate row")
        return OutboxBacklog(
            pending_count=cast(int, row["pending_count"]),
            overdue_count=cast(int, row["overdue_count"]),
            oldest_occurred_at=cast(datetime | None, row["oldest_occurred_at"]),
        )

    def orphan_relationships(self) -> OrphanRelationshipCounts:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT
                    (
                        SELECT count(*)::bigint
                        FROM company_relationship AS relationship
                        LEFT JOIN canonical_company AS source_company
                          ON source_company.company_id = relationship.from_company_id
                        LEFT JOIN canonical_company AS target_company
                          ON target_company.company_id = relationship.to_company_id
                        WHERE source_company.company_id IS NULL
                           OR target_company.company_id IS NULL
                    ) AS company_relationships,
                    (
                        SELECT count(*)::bigint
                        FROM related_record_link AS link
                        LEFT JOIN canonical_company AS company
                          ON company.company_id = link.company_id
                        LEFT JOIN related_record AS record
                          ON record.related_record_id = link.related_record_id
                        WHERE company.company_id IS NULL
                           OR record.related_record_id IS NULL
                    ) AS related_record_links
                """
            ).fetchone()
        if row is None:
            raise RuntimeError("orphan relationship query returned no aggregate row")
        return OrphanRelationshipCounts(
            company_relationships=cast(int, row["company_relationships"]),
            related_record_links=cast(int, row["related_record_links"]),
        )
