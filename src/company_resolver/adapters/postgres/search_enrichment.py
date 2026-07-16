from typing import Any, cast
from uuid import UUID

from anyio import to_thread
from psycopg import Connection
from psycopg.rows import dict_row

from company_resolver.modules.authorization import AuthorizedScope, Classification
from company_resolver.modules.search import SearchEnrichment

Row = dict[str, Any]


class PostgresSearchEnrichment:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    async def batch_get(
        self, company_ids: tuple[UUID, ...], scope: AuthorizedScope
    ) -> dict[UUID, SearchEnrichment]:
        return await to_thread.run_sync(self._batch_get, company_ids, scope)

    def _batch_get(
        self, company_ids: tuple[UUID, ...], scope: AuthorizedScope
    ) -> dict[UUID, SearchEnrichment]:
        if not company_ids:
            return {}
        classifications = [
            value.name for value in Classification if value <= scope.classification_ceiling
        ]
        with Connection[Row].connect(self._database_url, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT company.company_id, company.current_entity_version,
                       version.preferred_legal_name, version.jurisdiction_code,
                       version.legal_form_code, version.lifecycle_status,
                       company.updated_at,
                       COALESCE(confidence.confidence_band, 'unknown') AS confidence_band,
                       confidence.match_probability
                FROM canonical_company AS company
                JOIN canonical_company_version AS version
                  ON version.company_id = company.company_id
                 AND version.entity_version = company.current_entity_version
                LEFT JOIN LATERAL (
                    SELECT decision.confidence_band, decision.match_probability
                    FROM source_company_assignment AS assignment
                    JOIN match_decision AS decision
                      ON decision.decision_id = assignment.decision_id
                    WHERE assignment.company_id = company.company_id
                      AND assignment.assignment_status = 'active'
                    ORDER BY decision.match_probability ASC NULLS LAST,
                             decision.created_at DESC
                    LIMIT 1
                ) AS confidence ON true
                WHERE company.company_id = ANY(%(company_ids)s)
                  AND company.retired_at IS NULL
                  AND company.residency_partition = ANY(%(residencies)s)
                  AND company.security_classification = ANY(%(classifications)s)
                """,
                {
                    "company_ids": list(company_ids),
                    "residencies": list(scope.residency_partitions),
                    "classifications": classifications,
                },
            ).fetchall()
        return {
            cast(UUID, row["company_id"]): SearchEnrichment(
                company_id=cast(UUID, row["company_id"]),
                entity_version=cast(int, row["current_entity_version"]),
                preferred_name=cast(str, row["preferred_legal_name"]),
                jurisdiction=cast(str | None, row["jurisdiction_code"]),
                legal_form=cast(str | None, row["legal_form_code"]),
                status=cast(str, row["lifecycle_status"]),
                resolution_confidence=(
                    float(row["match_probability"])
                    if row["match_probability"] is not None
                    else None
                ),
                confidence_band=cast(str, row["confidence_band"]),
                updated_at=row["updated_at"],
            )
            for row in rows
        }
