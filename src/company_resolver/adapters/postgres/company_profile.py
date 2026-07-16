from typing import Any, cast
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row

from company_resolver.modules.authorization import AuthorizedScope, Classification
from company_resolver.modules.company_profile import (
    CompanyDetail,
    DecisionSummary,
    IdentifierValue,
    NameValue,
    SourceRecordSummary,
)

Row = dict[str, Any]


class PostgresCompanyProfileReader:
    """Read canonical details with mandatory residency and classification filters."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def get(self, company_id: UUID, scope: AuthorizedScope) -> CompanyDetail | None:
        classifications = self._classifications(scope)
        with self._connect() as connection:
            profile = connection.execute(
                """
                SELECT company.company_id, company.current_entity_version,
                       version.preferred_legal_name, version.jurisdiction_code,
                       version.legal_form_code, version.lifecycle_status,
                       company.residency_partition, company.security_classification,
                       company.updated_at,
                       COALESCE(confidence.confidence_band, 'unknown') AS confidence_band
                FROM canonical_company company
                JOIN canonical_company_version version
                  ON version.company_id = company.company_id
                 AND version.entity_version = company.current_entity_version
                LEFT JOIN LATERAL (
                    SELECT decision.confidence_band
                    FROM source_company_assignment assignment
                    JOIN match_decision decision ON decision.decision_id = assignment.decision_id
                    WHERE assignment.company_id = company.company_id
                      AND assignment.assignment_status = 'active'
                    ORDER BY decision.match_probability ASC NULLS LAST, decision.created_at DESC
                    LIMIT 1
                ) confidence ON true
                WHERE company.company_id = %(company_id)s
                  AND company.retired_at IS NULL
                  AND company.residency_partition = ANY(%(residencies)s)
                  AND company.security_classification = ANY(%(classifications)s)
                """,
                {
                    "company_id": company_id,
                    "residencies": list(scope.residency_partitions),
                    "classifications": list(classifications),
                },
            ).fetchone()
            if profile is None:
                return None
            names = connection.execute(
                """
                SELECT name_type, raw_name, normalized_name, is_preferred,
                       language_code, script_code
                FROM company_name
                WHERE company_id = %s AND valid_to IS NULL
                ORDER BY is_preferred DESC, name_type, raw_name
                """,
                (company_id,),
            ).fetchall()
            identifiers = connection.execute(
                """
                SELECT identifier_type, raw_value, normalized_value, authority,
                       jurisdiction_code, verification_status, is_authoritative
                FROM company_identifier
                WHERE company_id = %s AND valid_to IS NULL
                ORDER BY is_authoritative DESC, identifier_type, normalized_value
                """,
                (company_id,),
            ).fetchall()
            domains = connection.execute(
                """
                SELECT normalized_domain
                FROM company_domain
                WHERE company_id = %s AND valid_to IS NULL
                ORDER BY normalized_domain
                """,
                (company_id,),
            ).fetchall()
            addresses = connection.execute(
                """
                SELECT normalized_address
                FROM company_address
                WHERE company_id = %s AND valid_to IS NULL
                ORDER BY address_type, normalized_address
                """,
                (company_id,),
            ).fetchall()

        return CompanyDetail(
            company_id=cast(UUID, profile["company_id"]),
            entity_version=cast(int, profile["current_entity_version"]),
            preferred_legal_name=cast(str, profile["preferred_legal_name"]),
            jurisdiction_code=cast(str | None, profile["jurisdiction_code"]),
            legal_form_code=cast(str | None, profile["legal_form_code"]),
            lifecycle_status=cast(str, profile["lifecycle_status"]),
            residency_partition=cast(str, profile["residency_partition"]),
            security_classification=cast(str, profile["security_classification"]),
            names=tuple(
                NameValue(
                    name_type=cast(str, row["name_type"]),
                    raw_name=cast(str, row["raw_name"]),
                    normalized_name=cast(str, row["normalized_name"]),
                    preferred=cast(bool, row["is_preferred"]),
                    language_code=cast(str | None, row["language_code"]),
                    script_code=cast(str | None, row["script_code"]),
                )
                for row in names
            ),
            identifiers=tuple(
                IdentifierValue(
                    identifier_type=cast(str, row["identifier_type"]),
                    raw_value=cast(str, row["raw_value"]),
                    normalized_value=cast(str, row["normalized_value"]),
                    authority=cast(str | None, row["authority"]),
                    jurisdiction_code=cast(str | None, row["jurisdiction_code"]),
                    verification_status=cast(str, row["verification_status"]),
                    authoritative=cast(bool, row["is_authoritative"]),
                )
                for row in identifiers
            ),
            domains=tuple(cast(str, row["normalized_domain"]) for row in domains),
            addresses=tuple(cast(str, row["normalized_address"]) for row in addresses),
            resolution_confidence_band=cast(str, profile["confidence_band"]),
            updated_at=profile["updated_at"],
        )

    def source_records(
        self, company_id: UUID, scope: AuthorizedScope, *, limit: int = 50
    ) -> tuple[SourceRecordSummary, ...]:
        if limit < 1 or limit > 100 or not scope.allowed_source_systems:
            return ()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT source.source_record_id, source.source_system,
                       source.source_native_key, source.source_version,
                       assignment.assignment_status, source.ingested_at
                FROM source_company_assignment assignment
                JOIN source_record source ON source.source_record_id = assignment.source_record_id
                JOIN canonical_company company ON company.company_id = assignment.company_id
                WHERE assignment.company_id = %(company_id)s
                  AND company.residency_partition = ANY(%(residencies)s)
                  AND company.security_classification = ANY(%(classifications)s)
                  AND source.residency_partition = ANY(%(residencies)s)
                  AND source.security_classification = ANY(%(classifications)s)
                  AND source.source_system = ANY(%(sources)s)
                ORDER BY source.ingested_at DESC, source.source_record_id
                LIMIT %(limit)s
                """,
                {
                    "company_id": company_id,
                    "residencies": list(scope.residency_partitions),
                    "classifications": list(self._classifications(scope)),
                    "sources": list(scope.allowed_source_systems),
                    "limit": limit,
                },
            ).fetchall()
        return tuple(
            SourceRecordSummary(
                source_record_id=cast(UUID, row["source_record_id"]),
                source_system=cast(str, row["source_system"]),
                source_native_key=cast(str, row["source_native_key"]),
                source_version=cast(str, row["source_version"]),
                assignment_status=cast(str, row["assignment_status"]),
                ingested_at=row["ingested_at"],
            )
            for row in rows
        )

    def decision_history(
        self, company_id: UUID, scope: AuthorizedScope, *, limit: int = 100
    ) -> tuple[DecisionSummary, ...]:
        if limit < 1 or limit > 200:
            raise ValueError("decision history limit must be between 1 and 200")
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT decision.decision_id, decision.decision,
                       decision.confidence_band, decision.decision_origin,
                       decision.ruleset_version, decision.model_version,
                       decision.threshold_version, decision.reason_code,
                       decision.created_at
                FROM match_decision decision
                JOIN source_company_assignment assignment
                  ON assignment.decision_id = decision.decision_id
                JOIN canonical_company company ON company.company_id = assignment.company_id
                WHERE assignment.company_id = %(company_id)s
                  AND company.residency_partition = ANY(%(residencies)s)
                  AND company.security_classification = ANY(%(classifications)s)
                ORDER BY decision.created_at DESC, decision.decision_id
                LIMIT %(limit)s
                """,
                {
                    "company_id": company_id,
                    "residencies": list(scope.residency_partitions),
                    "classifications": list(self._classifications(scope)),
                    "limit": limit,
                },
            ).fetchall()
        return tuple(
            DecisionSummary(
                decision_id=cast(UUID, row["decision_id"]),
                decision=cast(str, row["decision"]),
                confidence_band=cast(str, row["confidence_band"]),
                decision_origin=cast(str, row["decision_origin"]),
                ruleset_version=cast(str, row["ruleset_version"]),
                model_version=cast(str | None, row["model_version"]),
                threshold_version=cast(str, row["threshold_version"]),
                reason_code=cast(str, row["reason_code"]),
                created_at=row["created_at"],
            )
            for row in rows
        )

    def _classifications(self, scope: AuthorizedScope) -> tuple[str, ...]:
        return tuple(item.name for item in Classification if item <= scope.classification_ceiling)
