from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from company_resolver.adapters.postgres.projection import (
    PostgresCompanyProjectionSource,
    PostgresProjectionStateStore,
)
from company_resolver.domain.errors import CompanyNotFound
from company_resolver.modules.projection import (
    CompanyProjector,
    ProjectionDisposition,
    ProjectionState,
)

pytestmark = pytest.mark.integration

COMPANY_ID = UUID("018fa7b9-21f4-7c55-8d3a-4f58b4a10331")
OTHER_COMPANY_ID = UUID("018fa7b9-21f4-7c55-8d3a-4f58b4a10332")
SOURCE_ID = UUID("018fa7b9-21f4-7c55-8d3a-4f58b4a10401")
SECOND_SOURCE_ID = UUID("018fa7b9-21f4-7c55-8d3a-4f58b4a10402")
DECISION_ID = UUID("018fa7b9-21f4-7c55-8d3a-4f58b4a10501")
SECOND_DECISION_ID = UUID("018fa7b9-21f4-7c55-8d3a-4f58b4a10502")
RELATED_RECORD_ID = UUID("018fa7b9-21f4-7c55-8d3a-4f58b4a10601")
UPDATED_AT = datetime(2026, 7, 16, 10, 15, 30, tzinfo=UTC)
INDEXED_AT = datetime(2026, 7, 16, 10, 15, 32, tzinfo=UTC)


def seed_projection_state(database_url: str) -> None:
    with psycopg.connect(database_url) as connection:
        for source_id, native_key in (
            (SOURCE_ID, "registry-1"),
            (SECOND_SOURCE_ID, "registry-2"),
        ):
            connection.execute(
                """
                INSERT INTO source_record (
                    source_record_id, source_system, source_native_key, source_version,
                    schema_version, extraction_version, payload_hash, raw_object_uri,
                    ingested_at, data_owner, residency_partition, security_classification
                ) VALUES (%s, 'registry', %s, '1', 'v1', 'v1', %s, %s, %s,
                          'registry-team', 'UK', 'INTERNAL')
                """,
                (
                    source_id,
                    native_key,
                    sha256(native_key.encode()).digest(),
                    f"s3://raw/{native_key}.json",
                    UPDATED_AT,
                ),
            )

        for company_id, name in (
            (COMPANY_ID, "ACME Bank plc"),
            (OTHER_COMPANY_ID, "Other Holdings Ltd"),
        ):
            connection.execute(
                """
                INSERT INTO canonical_company (
                    company_id, current_entity_version, created_at, updated_at,
                    residency_partition, security_classification
                ) VALUES (%s, %s, %s, %s, 'UK', 'INTERNAL')
                """,
                (company_id, 2 if company_id == COMPANY_ID else 1, UPDATED_AT, UPDATED_AT),
            )
            versions = (1, 2) if company_id == COMPANY_ID else (1,)
            for version in versions:
                preferred_name = name if version == 2 or company_id != COMPANY_ID else "ACME plc"
                connection.execute(
                    """
                    INSERT INTO canonical_company_version (
                        company_id, entity_version, preferred_legal_name, jurisdiction_code,
                        legal_form_code, lifecycle_status, incorporated_on,
                        survivorship_ruleset_version, effective_at, recorded_at, profile_hash
                    ) VALUES (%s, %s, %s, 'GB', %s, 'active', DATE '1988-04-12',
                              'survivorship-v1', %s, %s, %s)
                    """,
                    (
                        company_id,
                        version,
                        preferred_name,
                        "PLC" if company_id == COMPANY_ID else "LTD",
                        UPDATED_AT,
                        UPDATED_AT,
                        sha256(f"{company_id}:{version}".encode()).digest(),
                    ),
                )

        for decision_id, source_id, probability, band in (
            (DECISION_ID, SOURCE_ID, 0.98, "high"),
            (SECOND_DECISION_ID, SECOND_SOURCE_ID, None, "exact"),
        ):
            connection.execute(
                """
                INSERT INTO match_decision (
                    decision_id, source_record_id, candidate_company_id, decision,
                    match_probability, confidence_band, decision_origin, ruleset_version,
                    threshold_version, normalization_version, reason_code, created_at
                ) VALUES (%s, %s, %s, 'assign', %s, %s, 'automatic', 'rules-v1',
                          'thresholds-v1', 'normalization-v1', 'EXACT_IDENTIFIER', %s)
                """,
                (decision_id, source_id, COMPANY_ID, probability, band, UPDATED_AT),
            )
            connection.execute(
                """
                INSERT INTO source_company_assignment (
                    source_record_id, company_id, decision_id, assignment_status,
                    valid_during, entity_version, recorded_at
                ) VALUES (%s, %s, %s, 'active', tstzrange(%s, NULL, '[)'), 2, %s)
                """,
                (source_id, COMPANY_ID, decision_id, UPDATED_AT, UPDATED_AT),
            )

        for values in (
            (
                "legal", "ACME Bank plc", "acme bank", "acmebank", "acme bank",
                "en", "Latn", None, True, None,
            ),
            (
                "trading", "Acme Banking", "acme banking", "acmebanking",
                "acme banking", "en", "Latn", None, False, None,
            ),
            (
                "legal", "Old ACME plc", "old acme", "oldacme", "acme old",
                "en", "Latn", None, False, UPDATED_AT + timedelta(seconds=1),
            ),
        ):
            connection.execute(
                """
                INSERT INTO company_name (
                    company_id, name_type, raw_name, normalized_name, compact_name,
                    token_sorted_name, language_code, script_code, transliteration_method,
                    normalization_version, is_preferred, source_record_id, valid_from,
                    valid_to, introducing_entity_version, retiring_entity_version
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'normalization-v1',
                          %s, %s, %s, %s, 1, %s)
                """,
                (
                    COMPANY_ID,
                    *values[:9],
                    SOURCE_ID,
                    UPDATED_AT,
                    values[9],
                    2 if values[9] is not None else None,
                ),
            )

        connection.execute(
            """
            INSERT INTO company_identifier (
                company_id, identifier_type, authority, jurisdiction_code, raw_value,
                normalized_value, check_status, verification_status, is_authoritative,
                source_record_id, valid_from, introducing_entity_version
            ) VALUES (%s, 'company_number', 'companies_house', 'GB', '01234567',
                      '01234567', 'valid', 'verified', true, %s, %s, 1)
            """,
            (COMPANY_ID, SOURCE_ID, UPDATED_AT),
        )
        connection.execute(
            """
            INSERT INTO company_domain (
                company_id, raw_domain, normalized_domain, registrable_domain,
                verification_status, is_group_domain, is_service_provider,
                normalization_version, source_record_id, valid_from,
                introducing_entity_version
            ) VALUES (%s, 'WWW.AcmeBank.Example', 'www.acmebank.example',
                      'acmebank.example', 'verified', false, false,
                      'normalization-v1', %s, %s, 1)
            """,
            (COMPANY_ID, SOURCE_ID, UPDATED_AT),
        )
        connection.execute(
            """
            INSERT INTO company_address (
                company_id, address_type, raw_address, normalized_address,
                address_components, country_code, postal_code, locality,
                verification_status, normalization_version, source_record_id,
                valid_from, introducing_entity_version
            ) VALUES (%s, 'registered', '1 Example Street, London EC2A 1AA',
                      '1 example street london ec2a 1aa', %s, 'GB', 'EC2A 1AA',
                      'London', 'verified', 'normalization-v1', %s, %s, 1)
            """,
            (
                COMPANY_ID,
                Jsonb({"street": "1 Example Street"}),
                SOURCE_ID,
                UPDATED_AT,
            ),
        )
        connection.execute(
            """
            INSERT INTO company_relationship (
                from_company_id, to_company_id, relationship_type, valid_during,
                confidence_band, residency_partition, security_classification
            ) VALUES
                (%s, %s, 'subsidiary', daterange(CURRENT_DATE - 1, NULL, '[)'),
                 'verified', 'UK', 'INTERNAL'),
                (%s, %s, 'secret_relationship', NULL,
                 'verified', 'US', 'RESTRICTED')
            """,
            (COMPANY_ID, OTHER_COMPANY_ID, COMPANY_ID, OTHER_COMPANY_ID),
        )
        connection.execute(
            """
            INSERT INTO related_record (
                related_record_id, record_type, source_system, source_native_key,
                summary, residency_partition, security_classification, created_at
            ) VALUES (%s, 'document', 'dms', 'doc-1', '{}'::jsonb,
                      'UK', 'INTERNAL', %s)
            """,
            (RELATED_RECORD_ID, UPDATED_AT),
        )
        connection.execute(
            """
            INSERT INTO related_record_link (
                company_id, related_record_id, relationship_type, confidence_band,
                valid_during, created_at
            ) VALUES (%s, %s, 'subject', 'verified',
                      tstzrange(%s, NULL, '[)'), %s)
            """,
            (COMPANY_ID, RELATED_RECORD_ID, UPDATED_AT, UPDATED_AT),
        )


def test_postgres_source_builds_current_authoritative_projection(database_url: str) -> None:
    seed_projection_state(database_url)
    source = PostgresCompanyProjectionSource(database_url)
    state = PostgresProjectionStateStore(database_url)
    projector = CompanyProjector(
        source=source,
        state=state,
        projection_name="company-search",
        projection_version="company-search-v1",
    )

    plan = projector.prepare(
        COMPANY_ID,
        observed_entity_version=2,
        indexed_at=INDEXED_AT,
    )

    assert plan.disposition is ProjectionDisposition.APPLY
    assert plan.projection is not None
    document = plan.projection.document
    assert document["entity_version"] == 2
    assert document["preferred_name"] == "ACME Bank plc"
    assert document["preferred_name_normalized"] == "acme bank"
    assert document["aliases_flat"] == ["acme banking"]
    assert document["identifiers"] == [
        {
            "type": "company_number",
            "authority": "companies_house",
            "jurisdiction": "GB",
            "value": "01234567",
            "check_status": "valid",
            "verification_status": "verified",
            "authoritative": True,
        }
    ]
    assert document["domains"] == [
        {
            "value": "www.acmebank.example",
            "registrable_domain": "acmebank.example",
            "verification_status": "verified",
            "group_domain": False,
            "service_provider": False,
        }
    ]
    assert document["countries"] == ["GB"]
    assert document["cities"] == ["london"]
    assert document["postal_codes"] == ["ec2a 1aa"]
    assert document["relationship_counts"] == [
        {
            "scope": "company",
            "direction": "outbound",
            "type": "subsidiary",
            "record_type": None,
            "count": 1,
        },
        {
            "scope": "related_record",
            "direction": None,
            "type": "subject",
            "record_type": "document",
            "count": 1,
        },
    ]
    assert document["identity_confidence"] == {
        "assignment_count": 2,
        "bands": {"exact": 1, "high": 1},
        "probability_min": 0.98,
        "probability_max": 0.98,
        "probability_average": 0.98,
    }

    recorded = projector.record_applied(plan.projection, physical_index="companies-v1")
    assert recorded.disposition is ProjectionDisposition.APPLY
    duplicate = projector.prepare(
        COMPANY_ID,
        observed_entity_version=2,
        indexed_at=INDEXED_AT,
    )
    assert duplicate.disposition is ProjectionDisposition.DUPLICATE

    upgraded = CompanyProjector(
        source=source,
        state=state,
        projection_name="company-search",
        projection_version="company-search-v2",
    ).prepare(COMPANY_ID, observed_entity_version=2, indexed_at=INDEXED_AT)
    assert upgraded.disposition is ProjectionDisposition.REPAIR
    assert upgraded.projection is not None


def test_postgres_state_rejects_older_application_and_source_reports_missing_company(
    database_url: str,
) -> None:
    state = PostgresProjectionStateStore(database_url)
    current = ProjectionState(
        projection_name="company-search",
        company_id=COMPANY_ID,
        entity_version=5,
        projection_version="v1",
        content_hash=sha256(b"five").digest(),
        projected_at=INDEXED_AT,
    )
    assert state.advance(current).disposition is ProjectionDisposition.APPLY

    older = ProjectionState(
        projection_name="company-search",
        company_id=COMPANY_ID,
        entity_version=4,
        projection_version="v1",
        content_hash=sha256(b"four").digest(),
        projected_at=INDEXED_AT,
    )
    rejected = state.advance(older)
    assert rejected.disposition is ProjectionDisposition.STALE
    assert rejected.state == current
    assert state.load("company-search", COMPANY_ID) == current

    corrected = ProjectionState(
        projection_name="company-search",
        company_id=COMPANY_ID,
        entity_version=5,
        projection_version="v1",
        content_hash=sha256(b"corrected-five").digest(),
        projected_at=INDEXED_AT,
    )
    repaired = state.advance(corrected)
    assert repaired.disposition is ProjectionDisposition.REPAIR
    assert state.load("company-search", COMPANY_ID) == corrected

    with pytest.raises(CompanyNotFound):
        PostgresCompanyProjectionSource(database_url).load(COMPANY_ID)
