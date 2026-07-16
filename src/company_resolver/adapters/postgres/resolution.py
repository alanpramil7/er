from datetime import datetime
from typing import Any, cast
from uuid import NAMESPACE_URL, UUID, uuid5

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from company_resolver.domain.errors import CompanyNotFound, InvariantViolation
from company_resolver.modules.resolution.model import (
    BlockKind,
    CandidateBlock,
    CandidateCompany,
    IdentifierKey,
    ResolutionOutcome,
    ResolutionRunContext,
    ReviewRecord,
)

Row = dict[str, Any]


class PostgresResolutionRepository:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def lookup(self, block: CandidateBlock, *, limit: int) -> tuple[CandidateCompany, ...]:
        if limit < 1 or limit > 1000:
            raise ValueError("candidate block limit must be between 1 and 1000")
        with self._connect() as connection:
            company_ids = self._lookup_ids(connection, block, limit)
            return self._load_many(connection, company_ids)

    def load(self, company_id: UUID) -> CandidateCompany:
        with self._connect() as connection:
            companies = self._load_many(connection, (company_id,))
        if not companies:
            raise CompanyNotFound(str(company_id))
        return companies[0]

    def active_pin(self, source_record_id: UUID) -> UUID | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT company_id
                FROM assignment_pin
                WHERE source_record_id = %s AND active AND valid_during @> now()
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (source_record_id,),
            ).fetchone()
        return cast(UUID, row["company_id"]) if row is not None else None

    def source_cannot_links(self, source_record_id: UUID) -> frozenset[UUID]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT company_id
                FROM source_company_cannot_link
                WHERE source_record_id = %s AND active
                """,
                (source_record_id,),
            ).fetchall()
        return frozenset(cast(UUID, row["company_id"]) for row in rows)

    def relationship_prohibition(
        self, source_record_id: UUID, candidate_company_id: UUID
    ) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT r.relationship_type
                FROM source_company_assignment a
                JOIN company_relationship r
                  ON (
                      r.from_company_id = a.company_id
                      AND r.to_company_id = %s
                  ) OR (
                      r.to_company_id = a.company_id
                      AND r.from_company_id = %s
                  )
                WHERE a.source_record_id = %s
                  AND a.assignment_status = 'active'
                  AND a.valid_during @> now()
                  AND r.relationship_type IN ('parent', 'subsidiary', 'owner', 'branch')
                LIMIT 1
                """,
                (candidate_company_id, candidate_company_id, source_record_id),
            ).fetchone()
        if row is None:
            return None
        return f"KNOWN_{str(row['relationship_type']).upper()}_RELATIONSHIP"

    def _lookup_ids(
        self, connection: Connection[Row], block: CandidateBlock, limit: int
    ) -> tuple[UUID, ...]:
        if block.kind is BlockKind.EXACT_IDENTIFIER:
            identifier_type, authority, jurisdiction, value = block.values
            rows = connection.execute(
                """
                SELECT DISTINCT company_id
                FROM company_identifier
                WHERE identifier_type = %s
                  AND authority IS NOT DISTINCT FROM NULLIF(%s, '')
                  AND jurisdiction_code IS NOT DISTINCT FROM NULLIF(%s, '')
                  AND normalized_value = %s
                  AND verification_status = 'verified'
                  AND is_authoritative
                  AND valid_to IS NULL
                ORDER BY company_id
                LIMIT %s
                """,
                (identifier_type, authority, jurisdiction, value, limit),
            ).fetchall()
        elif block.kind is BlockKind.EXACT_DOMAIN:
            rows = connection.execute(
                """
                SELECT DISTINCT company_id
                FROM company_domain
                WHERE registrable_domain = %s AND valid_to IS NULL
                ORDER BY company_id
                LIMIT %s
                """,
                (block.values[0], limit),
            ).fetchall()
        elif block.kind is BlockKind.TOKEN_SORTED_JURISDICTION:
            rows = connection.execute(
                """
                SELECT DISTINCT n.company_id
                FROM company_name n
                JOIN canonical_company c ON c.company_id = n.company_id
                JOIN canonical_company_version v
                  ON v.company_id = c.company_id
                 AND v.entity_version = c.current_entity_version
                WHERE n.valid_to IS NULL
                  AND COALESCE(n.token_sorted_name, n.normalized_name) = %s
                  AND v.jurisdiction_code IS NOT DISTINCT FROM NULLIF(%s, '')
                  AND c.retired_at IS NULL
                ORDER BY n.company_id
                LIMIT %s
                """,
                (block.values[0], block.values[1], limit),
            ).fetchall()
        elif block.kind is BlockKind.TRIGRAM_NAME_COUNTRY:
            rows = connection.execute(
                """
                SELECT DISTINCT n.company_id, similarity(n.normalized_name, %s) AS score
                FROM company_name n
                JOIN canonical_company c ON c.company_id = n.company_id
                JOIN canonical_company_version v
                  ON v.company_id = c.company_id
                 AND v.entity_version = c.current_entity_version
                WHERE n.valid_to IS NULL
                  AND n.normalized_name %% %s
                  AND v.jurisdiction_code IS NOT DISTINCT FROM NULLIF(%s, '')
                  AND c.retired_at IS NULL
                ORDER BY score DESC, n.company_id
                LIMIT %s
                """,
                (block.values[0], block.values[0], block.values[1], limit),
            ).fetchall()
        elif block.kind is BlockKind.NAME_POSTAL_PREFIX:
            rows = connection.execute(
                """
                SELECT DISTINCT n.company_id
                FROM company_name n
                JOIN company_address a ON a.company_id = n.company_id
                JOIN canonical_company c ON c.company_id = n.company_id
                JOIN canonical_company_version v
                  ON v.company_id = c.company_id
                 AND v.entity_version = c.current_entity_version
                WHERE n.valid_to IS NULL AND a.valid_to IS NULL
                  AND n.normalized_name %% %s
                  AND a.postal_code LIKE %s
                  AND v.jurisdiction_code IS NOT DISTINCT FROM NULLIF(%s, '')
                  AND c.retired_at IS NULL
                ORDER BY n.company_id
                LIMIT %s
                """,
                (block.values[0], f"{block.values[1]}%", block.values[2], limit),
            ).fetchall()
        elif block.kind is BlockKind.NAME_CITY:
            rows = connection.execute(
                """
                SELECT DISTINCT n.company_id
                FROM company_name n
                JOIN company_address a ON a.company_id = n.company_id
                JOIN canonical_company c ON c.company_id = n.company_id
                JOIN canonical_company_version v
                  ON v.company_id = c.company_id
                 AND v.entity_version = c.current_entity_version
                WHERE n.valid_to IS NULL AND a.valid_to IS NULL
                  AND n.normalized_name %% %s
                  AND lower(a.locality) = %s
                  AND v.jurisdiction_code IS NOT DISTINCT FROM NULLIF(%s, '')
                  AND c.retired_at IS NULL
                ORDER BY n.company_id
                LIMIT %s
                """,
                (block.values[0], block.values[1], block.values[2], limit),
            ).fetchall()
        else:
            search_value = block.values[0]
            jurisdiction = block.values[1] if len(block.values) > 1 else ""
            rows = connection.execute(
                """
                SELECT DISTINCT n.company_id
                FROM company_name n
                JOIN canonical_company c ON c.company_id = n.company_id
                JOIN canonical_company_version v
                  ON v.company_id = c.company_id
                 AND v.entity_version = c.current_entity_version
                WHERE n.valid_to IS NULL
                  AND n.normalized_name LIKE %s
                  AND v.jurisdiction_code IS NOT DISTINCT FROM NULLIF(%s, '')
                  AND c.retired_at IS NULL
                ORDER BY n.company_id
                LIMIT %s
                """,
                (f"{search_value}%", jurisdiction, limit),
            ).fetchall()
        return tuple(cast(UUID, row["company_id"]) for row in rows)

    def _load_many(
        self, connection: Connection[Row], company_ids: tuple[UUID, ...]
    ) -> tuple[CandidateCompany, ...]:
        companies: list[CandidateCompany] = []
        for company_id in company_ids:
            row = connection.execute(
                """
                SELECT c.company_id, c.current_entity_version,
                       v.preferred_legal_name, v.jurisdiction_code,
                       (SELECT count(*)
                        FROM source_company_assignment a
                        WHERE a.company_id = c.company_id
                          AND a.assignment_status = 'active'
                          AND a.valid_during @> now()) AS cluster_size
                FROM canonical_company c
                JOIN canonical_company_version v
                  ON v.company_id = c.company_id
                 AND v.entity_version = c.current_entity_version
                WHERE c.company_id = %s AND c.retired_at IS NULL
                """,
                (company_id,),
            ).fetchone()
            if row is None:
                continue
            names = connection.execute(
                """
                SELECT normalized_name, token_sorted_name, transliteration_method
                FROM company_name
                WHERE company_id = %s AND valid_to IS NULL
                ORDER BY is_preferred DESC, company_name_id
                """,
                (company_id,),
            ).fetchall()
            identifiers = connection.execute(
                """
                SELECT identifier_type, authority, jurisdiction_code,
                       normalized_value, verification_status, is_authoritative
                FROM company_identifier
                WHERE company_id = %s AND valid_to IS NULL
                ORDER BY identifier_type, normalized_value
                """,
                (company_id,),
            ).fetchall()
            domains = connection.execute(
                "SELECT registrable_domain FROM company_domain "
                "WHERE company_id = %s AND valid_to IS NULL ORDER BY registrable_domain",
                (company_id,),
            ).fetchall()
            addresses = connection.execute(
                "SELECT normalized_address FROM company_address "
                "WHERE company_id = %s AND valid_to IS NULL ORDER BY normalized_address",
                (company_id,),
            ).fetchall()
            phones = connection.execute(
                "SELECT normalized_e164 FROM company_phone "
                "WHERE company_id = %s AND valid_to IS NULL AND normalized_e164 IS NOT NULL "
                "ORDER BY normalized_e164",
                (company_id,),
            ).fetchall()
            companies.append(
                CandidateCompany(
                    company_id=cast(UUID, row["company_id"]),
                    entity_version=cast(int, row["current_entity_version"]),
                    preferred_legal_name=cast(str, row["preferred_legal_name"]),
                    jurisdiction_code=cast(str | None, row["jurisdiction_code"]),
                    normalized_names=tuple(cast(str, item["normalized_name"]) for item in names),
                    token_sorted_names=tuple(
                        cast(str, item["token_sorted_name"])
                        for item in names
                        if item["token_sorted_name"] is not None
                    ),
                    transliterated_names=tuple(
                        cast(str, item["normalized_name"])
                        for item in names
                        if item["transliteration_method"] is not None
                    ),
                    identifiers=tuple(
                        IdentifierKey(
                            identifier_type=cast(str, item["identifier_type"]),
                            authority=cast(str | None, item["authority"]),
                            jurisdiction_code=cast(str | None, item["jurisdiction_code"]),
                            normalized_value=cast(str, item["normalized_value"]),
                            verified=item["verification_status"] == "verified",
                            authoritative=cast(bool, item["is_authoritative"]),
                        )
                        for item in identifiers
                    ),
                    domains=tuple(cast(str, item["registrable_domain"]) for item in domains),
                    addresses=tuple(cast(str, item["normalized_address"]) for item in addresses),
                    phones=tuple(cast(str, item["normalized_e164"]) for item in phones),
                    cluster_size=cast(int, row["cluster_size"]),
                )
            )
        return tuple(companies)


class PostgresReviewStore:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def persist(self, outcome: ResolutionOutcome, context: ResolutionRunContext) -> UUID:
        if outcome.plan.decision.value != "review":
            raise InvariantViolation("only review outcomes can enter the steward queue")
        candidate_key = ",".join(str(item.company.company_id) for item in outcome.ranked_candidates)
        identity = (
            f"review:{outcome.plan.source_record_id}:{outcome.plan.ruleset_version}:"
            f"{outcome.plan.normalization_version}:{candidate_key}"
        )
        review_id = uuid5(NAMESPACE_URL, identity)
        decision_id = uuid5(NAMESPACE_URL, f"{identity}:decision")
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT review_id FROM steward_review WHERE review_id = %s",
                (review_id,),
            ).fetchone()
            if existing is not None:
                return review_id
            best = outcome.ranked_candidates[0]
            connection.execute(
                """
                INSERT INTO match_decision (
                    decision_id, source_record_id, candidate_company_id, decision,
                    match_probability, confidence_band, decision_origin,
                    ruleset_version, model_version, threshold_version,
                    normalization_version, reason_code, created_at
                ) VALUES (%s, %s, %s, 'review', %s, 'ambiguous', 'automatic',
                          %s, 'fellegi-sunter-weighted-v1', 'thresholds-v1',
                          %s, %s, %s)
                """,
                (
                    decision_id,
                    outcome.plan.source_record_id,
                    best.company.company_id,
                    best.probability,
                    outcome.plan.ruleset_version,
                    outcome.plan.normalization_version,
                    outcome.plan.reason_code,
                    context.decided_at,
                ),
            )
            for evidence in best.evidence:
                connection.execute(
                    """
                    INSERT INTO match_feature_evidence (
                        decision_id, feature_name, evidence_kind, source_value_hash,
                        candidate_value_hash, comparison_level, feature_value,
                        match_weight, explanation, ruleset_version
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        decision_id,
                        evidence.feature_name,
                        evidence.kind.value,
                        evidence.source_value_hash,
                        evidence.candidate_value_hash,
                        evidence.comparison,
                        evidence.feature_value,
                        evidence.match_weight,
                        evidence.explanation,
                        evidence.ruleset_version,
                    ),
                )
            connection.execute(
                """
                INSERT INTO steward_review (
                    review_id, source_record_id, status, priority, reason_code,
                    ruleset_version, model_version, threshold_version, created_at
                ) VALUES (%s, %s, 'open', 0, %s, %s,
                          'fellegi-sunter-weighted-v1', 'thresholds-v1', %s)
                """,
                (
                    review_id,
                    outcome.plan.source_record_id,
                    outcome.plan.reason_code,
                    outcome.plan.ruleset_version,
                    context.decided_at,
                ),
            )
            for rank, candidate in enumerate(outcome.ranked_candidates, start=1):
                connection.execute(
                    """
                    INSERT INTO steward_review_candidate (
                        review_id, company_id, rank, match_probability, evidence_summary
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        review_id,
                        candidate.company.company_id,
                        rank,
                        candidate.probability,
                        Jsonb(
                            {
                                "total_weight": candidate.total_weight,
                                "exact_identity_anchor": candidate.exact_identity_anchor,
                                "blocks": [item.value for item in candidate.block_kinds],
                                "prohibited_reason": candidate.prohibited_reason,
                            }
                        ),
                    ),
                )
        return review_id

    def open_for_source(self, source_record_id: UUID) -> tuple[ReviewRecord, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT review_id, status, reason_code, created_at
                FROM steward_review
                WHERE source_record_id = %s AND status = 'open'
                ORDER BY created_at, review_id
                """,
                (source_record_id,),
            ).fetchall()
            records: list[ReviewRecord] = []
            for row in rows:
                candidates = connection.execute(
                    """
                    SELECT company_id
                    FROM steward_review_candidate
                    WHERE review_id = %s
                    ORDER BY rank
                    """,
                    (row["review_id"],),
                ).fetchall()
                records.append(
                    ReviewRecord(
                        review_id=cast(UUID, row["review_id"]),
                        source_record_id=source_record_id,
                        status=cast(str, row["status"]),
                        reason_code=cast(str, row["reason_code"]),
                        candidate_company_ids=tuple(
                            cast(UUID, item["company_id"]) for item in candidates
                        ),
                        created_at=cast(datetime, row["created_at"]),
                    )
                )
        return tuple(records)
