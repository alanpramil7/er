from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row

from company_resolver.domain.errors import CompanyNotFound
from company_resolver.domain.model import IdentifierVerification
from company_resolver.modules.projection import (
    CompanyAddress,
    CompanyDomain,
    CompanyIdentifier,
    CompanyName,
    CompanyProjectionSourceData,
    IdentityConfidenceSummary,
    ProjectionDisposition,
    ProjectionState,
    ProjectionStateUpdate,
    RelationshipCount,
    classify_projection,
)

Row = dict[str, Any]


class PostgresCompanyProjectionSource:
    """Reads one coherent, current company projection source from PostgreSQL."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def load(self, company_id: UUID) -> CompanyProjectionSourceData:
        with self._connect() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            company = connection.execute(
                """
                SELECT c.company_id, c.current_entity_version, c.updated_at, c.retired_at,
                       c.merged_into_company_id, c.residency_partition,
                       c.security_classification, v.preferred_legal_name,
                       v.jurisdiction_code, v.legal_form_code, v.lifecycle_status,
                       v.incorporated_on, v.dissolved_on
                FROM canonical_company AS c
                JOIN canonical_company_version AS v
                  ON v.company_id = c.company_id
                 AND v.entity_version = c.current_entity_version
                WHERE c.company_id = %s
                """,
                (company_id,),
            ).fetchone()
            if company is None:
                raise CompanyNotFound(str(company_id))

            entity_version = cast(int, company["current_entity_version"])
            names = self._load_names(connection, company_id, entity_version)
            identifiers = self._load_identifiers(connection, company_id, entity_version)
            domains = self._load_domains(connection, company_id, entity_version)
            addresses = self._load_addresses(connection, company_id, entity_version)
            source_systems = self._load_source_systems(connection, company_id)
            relationships = self._load_relationship_counts(
                connection,
                company_id,
                residency_partition=cast(str, company["residency_partition"]),
                security_classification=cast(str, company["security_classification"]),
            )
            confidence = self._load_confidence(connection, company_id)

        return CompanyProjectionSourceData(
            company_id=cast(UUID, company["company_id"]),
            entity_version=entity_version,
            preferred_name=cast(str, company["preferred_legal_name"]),
            jurisdiction_code=cast(str | None, company["jurisdiction_code"]),
            legal_form_code=cast(str | None, company["legal_form_code"]),
            lifecycle_status=cast(str, company["lifecycle_status"]),
            incorporated_on=cast(date | None, company["incorporated_on"]),
            dissolved_on=cast(date | None, company["dissolved_on"]),
            retired_at=cast(datetime | None, company["retired_at"]),
            merged_into_company_id=cast(UUID | None, company["merged_into_company_id"]),
            residency_partition=cast(str, company["residency_partition"]),
            security_classification=cast(str, company["security_classification"]),
            updated_at=cast(datetime, company["updated_at"]),
            names=names,
            identifiers=identifiers,
            domains=domains,
            addresses=addresses,
            source_systems=source_systems,
            relationship_counts=relationships,
            identity_confidence=confidence,
        )

    @staticmethod
    def _load_names(
        connection: Connection[Row], company_id: UUID, entity_version: int
    ) -> tuple[CompanyName, ...]:
        rows = connection.execute(
            """
            SELECT DISTINCT name_type, raw_name, normalized_name, compact_name,
                   token_sorted_name, language_code, script_code,
                   transliteration_method, is_preferred
            FROM company_name
            WHERE company_id = %s
              AND valid_to IS NULL
              AND introducing_entity_version <= %s
              AND (retiring_entity_version IS NULL OR retiring_entity_version > %s)
            ORDER BY is_preferred DESC, name_type, normalized_name, raw_name,
                     compact_name NULLS FIRST, token_sorted_name NULLS FIRST,
                     language_code NULLS FIRST, script_code NULLS FIRST,
                     transliteration_method NULLS FIRST
            """,
            (company_id, entity_version, entity_version),
        ).fetchall()
        return tuple(
            CompanyName(
                name_type=cast(str, row["name_type"]),
                value=cast(str, row["raw_name"]),
                normalized=cast(str, row["normalized_name"]),
                compact=cast(str | None, row["compact_name"]),
                token_sorted=cast(str | None, row["token_sorted_name"]),
                language_code=cast(str | None, row["language_code"]),
                script_code=cast(str | None, row["script_code"]),
                transliteration_method=cast(str | None, row["transliteration_method"]),
                is_preferred=cast(bool, row["is_preferred"]),
            )
            for row in rows
        )

    @staticmethod
    def _load_identifiers(
        connection: Connection[Row], company_id: UUID, entity_version: int
    ) -> tuple[CompanyIdentifier, ...]:
        rows = connection.execute(
            """
            SELECT DISTINCT identifier_type, authority, jurisdiction_code,
                   normalized_value, check_status, verification_status, is_authoritative
            FROM company_identifier
            WHERE company_id = %s
              AND valid_to IS NULL
              AND introducing_entity_version <= %s
              AND (retiring_entity_version IS NULL OR retiring_entity_version > %s)
            ORDER BY identifier_type, normalized_value, authority NULLS FIRST,
                     jurisdiction_code NULLS FIRST, check_status NULLS FIRST,
                     verification_status, is_authoritative DESC
            """,
            (company_id, entity_version, entity_version),
        ).fetchall()
        return tuple(
            CompanyIdentifier(
                identifier_type=cast(str, row["identifier_type"]),
                authority=cast(str | None, row["authority"]),
                jurisdiction_code=cast(str | None, row["jurisdiction_code"]),
                value=cast(str, row["normalized_value"]),
                check_status=cast(str | None, row["check_status"]),
                verification_status=IdentifierVerification(
                    cast(str, row["verification_status"])
                ),
                is_authoritative=cast(bool, row["is_authoritative"]),
            )
            for row in rows
        )

    @staticmethod
    def _load_domains(
        connection: Connection[Row], company_id: UUID, entity_version: int
    ) -> tuple[CompanyDomain, ...]:
        rows = connection.execute(
            """
            SELECT DISTINCT normalized_domain, registrable_domain, verification_status,
                   is_group_domain, is_service_provider
            FROM company_domain
            WHERE company_id = %s
              AND valid_to IS NULL
              AND introducing_entity_version <= %s
              AND (retiring_entity_version IS NULL OR retiring_entity_version > %s)
            ORDER BY normalized_domain, registrable_domain, verification_status,
                     is_group_domain, is_service_provider
            """,
            (company_id, entity_version, entity_version),
        ).fetchall()
        return tuple(
            CompanyDomain(
                value=cast(str, row["normalized_domain"]),
                registrable_domain=cast(str, row["registrable_domain"]),
                verification_status=cast(str, row["verification_status"]),
                is_group_domain=cast(bool, row["is_group_domain"]),
                is_service_provider=cast(bool, row["is_service_provider"]),
            )
            for row in rows
        )

    @staticmethod
    def _load_addresses(
        connection: Connection[Row], company_id: UUID, entity_version: int
    ) -> tuple[CompanyAddress, ...]:
        rows = connection.execute(
            """
            SELECT DISTINCT address_type, normalized_address, address_components,
                   country_code, locality, postal_code, verification_status
            FROM company_address
            WHERE company_id = %s
              AND valid_to IS NULL
              AND introducing_entity_version <= %s
              AND (retiring_entity_version IS NULL OR retiring_entity_version > %s)
            ORDER BY address_type, normalized_address, country_code NULLS FIRST,
                     locality NULLS FIRST, postal_code NULLS FIRST, verification_status
            """,
            (company_id, entity_version, entity_version),
        ).fetchall()
        return tuple(
            CompanyAddress(
                address_type=cast(str, row["address_type"]),
                normalized=cast(str, row["normalized_address"]),
                components=cast(Mapping[str, object], row["address_components"]),
                country_code=cast(str | None, row["country_code"]),
                city=cast(str | None, row["locality"]),
                postal_code=cast(str | None, row["postal_code"]),
                verification_status=cast(str, row["verification_status"]),
            )
            for row in rows
        )

    @staticmethod
    def _load_source_systems(
        connection: Connection[Row], company_id: UUID
    ) -> tuple[str, ...]:
        rows = connection.execute(
            """
            SELECT DISTINCT source.source_system
            FROM source_company_assignment AS assignment
            JOIN source_record AS source
              ON source.source_record_id = assignment.source_record_id
            WHERE assignment.company_id = %s
              AND assignment.assignment_status = 'active'
              AND assignment.valid_during @> now()
            ORDER BY source.source_system
            """,
            (company_id,),
        ).fetchall()
        return tuple(cast(str, row["source_system"]) for row in rows)

    @staticmethod
    def _load_relationship_counts(
        connection: Connection[Row],
        company_id: UUID,
        *,
        residency_partition: str,
        security_classification: str,
    ) -> tuple[RelationshipCount, ...]:
        rows = connection.execute(
            """
            SELECT scope, direction, relationship_type, record_type, relationship_count
            FROM (
                SELECT 'company'::text AS scope,
                       CASE WHEN from_company_id = %(company_id)s
                            THEN 'outbound' ELSE 'inbound' END AS direction,
                       relationship_type,
                       NULL::text AS record_type,
                       count(*)::bigint AS relationship_count
                FROM company_relationship
                WHERE (from_company_id = %(company_id)s OR to_company_id = %(company_id)s)
                  AND (valid_during IS NULL OR valid_during @> CURRENT_DATE)
                  AND residency_partition = %(residency_partition)s
                  AND security_classification = %(security_classification)s
                GROUP BY direction, relationship_type

                UNION ALL

                SELECT 'related_record'::text AS scope,
                       NULL::text AS direction,
                       link.relationship_type,
                       record.record_type,
                       count(*)::bigint AS relationship_count
                FROM related_record_link AS link
                JOIN related_record AS record
                  ON record.related_record_id = link.related_record_id
                WHERE link.company_id = %(company_id)s
                  AND (link.valid_during IS NULL OR link.valid_during @> now())
                  AND record.residency_partition = %(residency_partition)s
                  AND record.security_classification = %(security_classification)s
                GROUP BY link.relationship_type, record.record_type
            ) AS counts
            ORDER BY scope, direction NULLS FIRST, relationship_type, record_type NULLS FIRST
            """,
            {
                "company_id": company_id,
                "residency_partition": residency_partition,
                "security_classification": security_classification,
            },
        ).fetchall()
        return tuple(
            RelationshipCount(
                scope=cast(str, row["scope"]),
                direction=cast(str | None, row["direction"]),
                relationship_type=cast(str, row["relationship_type"]),
                record_type=cast(str | None, row["record_type"]),
                count=cast(int, row["relationship_count"]),
            )
            for row in rows
        )

    @staticmethod
    def _load_confidence(
        connection: Connection[Row], company_id: UUID
    ) -> IdentityConfidenceSummary:
        rows = connection.execute(
            """
            WITH active AS (
                SELECT decision.confidence_band, decision.match_probability
                FROM source_company_assignment AS assignment
                JOIN match_decision AS decision
                  ON decision.decision_id = assignment.decision_id
                WHERE assignment.company_id = %s
                  AND assignment.assignment_status = 'active'
                  AND assignment.valid_during @> now()
            ), totals AS (
                SELECT count(*)::bigint AS assignment_count,
                       min(match_probability) AS probability_min,
                       max(match_probability) AS probability_max,
                       avg(match_probability) AS probability_average
                FROM active
            ), bands AS (
                SELECT confidence_band, count(*)::bigint AS band_count
                FROM active
                GROUP BY confidence_band
            )
            SELECT totals.assignment_count, totals.probability_min,
                   totals.probability_max, totals.probability_average,
                   bands.confidence_band, bands.band_count
            FROM totals
            LEFT JOIN bands ON true
            ORDER BY bands.confidence_band NULLS FIRST
            """,
            (company_id,),
        ).fetchall()
        first = rows[0]
        bands = tuple(
            (cast(str, row["confidence_band"]), cast(int, row["band_count"]))
            for row in rows
            if row["confidence_band"] is not None
        )
        return IdentityConfidenceSummary(
            assignment_count=cast(int, first["assignment_count"]),
            confidence_bands=bands,
            probability_min=_optional_float(first["probability_min"]),
            probability_max=_optional_float(first["probability_max"]),
            probability_average=_optional_float(first["probability_average"]),
        )


class PostgresProjectionStateStore:
    """Serializes projection-state transitions without touching the event outbox."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def load(self, projection_name: str, company_id: UUID) -> ProjectionState | None:
        with self._connect() as connection:
            return self._load_state(connection, projection_name, company_id)

    @staticmethod
    def _load_state(
        connection: Connection[Row], projection_name: str, company_id: UUID
    ) -> ProjectionState | None:
        row = connection.execute(
            """
            SELECT projection_name, aggregate_id, aggregate_version,
                   projection_version, content_hash, projected_at, physical_index
            FROM projection_state
            WHERE projection_name = %s AND aggregate_id = %s
            """,
            (projection_name, company_id),
        ).fetchone()
        return _state_from_row(row) if row is not None else None

    def advance(self, candidate: ProjectionState) -> ProjectionStateUpdate:
        with self._connect() as connection:
            lock_key = f"{candidate.projection_name}:{candidate.company_id}"
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (lock_key,),
            )
            current = self._load_state(
                connection,
                candidate.projection_name,
                candidate.company_id,
            )
            disposition = classify_projection(
                current,
                entity_version=candidate.entity_version,
                projection_version=candidate.projection_version,
                content_hash=candidate.content_hash,
                physical_index=candidate.physical_index,
            )
            if disposition in {ProjectionDisposition.APPLY, ProjectionDisposition.REPAIR}:
                connection.execute(
                    """
                    INSERT INTO projection_state (
                        projection_name, aggregate_id, aggregate_version,
                        projection_version, content_hash, projected_at, physical_index
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (projection_name, aggregate_id) DO UPDATE SET
                        aggregate_version = EXCLUDED.aggregate_version,
                        projection_version = EXCLUDED.projection_version,
                        content_hash = EXCLUDED.content_hash,
                        projected_at = EXCLUDED.projected_at,
                        physical_index = EXCLUDED.physical_index
                    """,
                    (
                        candidate.projection_name,
                        candidate.company_id,
                        candidate.entity_version,
                        candidate.projection_version,
                        candidate.content_hash,
                        candidate.projected_at,
                        candidate.physical_index,
                    ),
                )
                resulting_state = candidate
            else:
                resulting_state = cast(ProjectionState, current)
        return ProjectionStateUpdate(disposition=disposition, state=resulting_state)


def _optional_float(value: object) -> float | None:
    if value is None:
        return None
    return float(cast(Decimal, value))


def _state_from_row(row: Row) -> ProjectionState:
    return ProjectionState(
        projection_name=cast(str, row["projection_name"]),
        company_id=cast(UUID, row["aggregate_id"]),
        entity_version=cast(int, row["aggregate_version"]),
        projection_version=cast(str, row["projection_version"]),
        content_hash=bytes(row["content_hash"]),
        projected_at=cast(datetime, row["projected_at"]),
        physical_index=cast(str | None, row["physical_index"]),
    )
