from typing import Any, cast
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row

from company_resolver.modules.authorization import AuthorizedScope, Classification
from company_resolver.modules.relationships import (
    CursorCodec,
    Direction,
    OneHopRequest,
    RelationshipItem,
    RelationshipPage,
)

Row = dict[str, Any]


class PostgresRelationshipRetrieval:
    """Bounded one-hop retrieval with authorization applied in PostgreSQL."""

    def __init__(self, database_url: str, cursor_codec: CursorCodec) -> None:
        self._database_url = database_url
        self._cursor_codec = cursor_codec

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def retrieve(
        self,
        company_id: UUID,
        request: OneHopRequest,
        scope: AuthorizedScope,
    ) -> RelationshipPage:
        if request.limit > scope.max_relationship_page_size:
            raise ValueError("relationship limit exceeds the authorized maximum")
        after = ""
        if request.cursor is not None:
            after = self._cursor_codec.decode(
                request.cursor,
                company_id=company_id,
                scope_id=scope.scope_id,
            )

        classifications = tuple(
            item.name for item in Classification if item <= scope.classification_ceiling
        )
        with self._connect() as connection:
            visible_root = connection.execute(
                """
                SELECT 1
                FROM canonical_company
                WHERE company_id = %s
                  AND retired_at IS NULL
                  AND residency_partition = ANY(%s)
                  AND security_classification = ANY(%s)
                """,
                (company_id, list(scope.residency_partitions), list(classifications)),
            ).fetchone()
            if visible_root is None:
                return RelationshipPage(items=(), next_cursor=None)
            company_items = self._company_items(
                connection,
                company_id,
                request,
                scope,
                classifications,
                after,
            )
            related_items = self._related_items(
                connection,
                company_id,
                request,
                scope,
                classifications,
                after,
            )

        merged = sorted((*company_items, *related_items), key=lambda item: item.sort_key)
        page_items = tuple(merged[: request.limit])
        next_cursor = None
        if len(merged) > request.limit and page_items:
            next_cursor = self._cursor_codec.encode(
                company_id=company_id,
                scope_id=scope.scope_id,
                sort_key=page_items[-1].sort_key,
            )
        return RelationshipPage(items=page_items, next_cursor=next_cursor)

    def _company_items(
        self,
        connection: Connection[Row],
        company_id: UUID,
        request: OneHopRequest,
        scope: AuthorizedScope,
        classifications: tuple[str, ...],
        after: str,
    ) -> tuple[RelationshipItem, ...]:
        rows = connection.execute(
            """
            WITH visible_relationships AS (
                SELECT relationship_type, to_company_id AS target_id, 'outgoing' AS direction,
                       confidence_band, residency_partition, security_classification
                FROM company_relationship
                WHERE from_company_id = %(company_id)s
                UNION ALL
                SELECT relationship_type, from_company_id AS target_id, 'incoming' AS direction,
                       confidence_band, residency_partition, security_classification
                FROM company_relationship
                WHERE to_company_id = %(company_id)s
            ), current_profiles AS (
                SELECT version.company_id, version.preferred_legal_name
                FROM canonical_company_version version
                JOIN canonical_company company ON company.company_id = version.company_id
                WHERE version.entity_version = company.current_entity_version
                  AND company.retired_at IS NULL
                  AND company.residency_partition = ANY(%(residencies)s)
                  AND company.security_classification = ANY(%(classifications)s)
            )
            SELECT relationship_type, target_id, direction, confidence_band,
                   profile.preferred_legal_name,
                   'company:' || relationship_type || ':' || target_id::text AS sort_key
            FROM visible_relationships relationship
            JOIN current_profiles profile ON profile.company_id = relationship.target_id
            WHERE relationship.residency_partition = ANY(%(residencies)s)
              AND relationship.security_classification = ANY(%(classifications)s)
              AND (
                    cardinality(%(types)s::text[]) = 0
                    OR relationship.relationship_type = ANY(%(types)s)
              )
              AND 'company:' || relationship_type || ':' || target_id::text > %(after)s
            ORDER BY sort_key
            LIMIT %(limit)s
            """,
            {
                "company_id": company_id,
                "residencies": list(scope.residency_partitions),
                "classifications": list(classifications),
                "types": list(request.relationship_types),
                "after": after,
                "limit": request.limit + 1,
            },
        ).fetchall()
        return tuple(
            RelationshipItem(
                target_kind="company",
                target_id=cast(UUID, row["target_id"]),
                relationship_type=cast(str, row["relationship_type"]),
                direction=Direction(cast(str, row["direction"])),
                display_name=cast(str, row["preferred_legal_name"]),
                confidence_band=cast(str, row["confidence_band"]),
                summary={},
                sort_key=cast(str, row["sort_key"]),
            )
            for row in rows
        )

    def _related_items(
        self,
        connection: Connection[Row],
        company_id: UUID,
        request: OneHopRequest,
        scope: AuthorizedScope,
        classifications: tuple[str, ...],
        after: str,
    ) -> tuple[RelationshipItem, ...]:
        if not scope.allowed_related_record_types or not scope.allowed_source_systems:
            return ()
        rows = connection.execute(
            """
            SELECT record.related_record_id AS target_id, link.relationship_type,
                   link.confidence_band, record.record_type, record.summary,
                   'record:' || record.record_type || ':' || record.related_record_id::text
                       AS sort_key
            FROM related_record_link link
            JOIN related_record record ON record.related_record_id = link.related_record_id
            WHERE link.company_id = %(company_id)s
              AND record.residency_partition = ANY(%(residencies)s)
              AND record.security_classification = ANY(%(classifications)s)
              AND record.record_type = ANY(%(record_types)s)
              AND record.source_system = ANY(%(source_systems)s)
              AND (
                    cardinality(%(types)s::text[]) = 0
                    OR link.relationship_type = ANY(%(types)s)
                    OR record.record_type = ANY(%(types)s)
              )
              AND 'record:' || record.record_type || ':' || record.related_record_id::text
                    > %(after)s
            ORDER BY sort_key
            LIMIT %(limit)s
            """,
            {
                "company_id": company_id,
                "residencies": list(scope.residency_partitions),
                "classifications": list(classifications),
                "record_types": list(scope.allowed_related_record_types),
                "source_systems": list(scope.allowed_source_systems),
                "types": list(request.relationship_types),
                "after": after,
                "limit": request.limit + 1,
            },
        ).fetchall()
        return tuple(
            RelationshipItem(
                target_kind=cast(str, row["record_type"]),
                target_id=cast(UUID, row["target_id"]),
                relationship_type=cast(str, row["relationship_type"]),
                direction=Direction.RELATED,
                display_name=self._display_name(cast(dict[str, object], row["summary"])),
                confidence_band=cast(str, row["confidence_band"]),
                summary=cast(dict[str, object], row["summary"]),
                sort_key=cast(str, row["sort_key"]),
            )
            for row in rows
        )

    def _display_name(self, summary: dict[str, object]) -> str:
        value = summary.get("display") or summary.get("name") or "Related record"
        return str(value)
