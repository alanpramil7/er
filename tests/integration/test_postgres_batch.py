from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from company_resolver.adapters.postgres.batch import PostgresBatchStore
from company_resolver.modules.batch.matching import DuckDBSplinkMatcher
from company_resolver.modules.batch.model import BatchRunRequest
from company_resolver.modules.batch.service import BatchResolutionModule

pytestmark = pytest.mark.integration


def test_postgres_duckdb_batch_persists_shadow_proposals_without_canonical_mutation(
    database_url: str, tmp_path: Path
) -> None:
    observed_at = datetime(2026, 7, 17, tzinfo=UTC)
    source_record_id = uuid4()
    company_id = uuid4()
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """
            INSERT INTO source_record (
                source_record_id, source_system, source_native_key, source_version,
                schema_version, extraction_version, payload_hash, raw_object_uri,
                ingested_at, data_owner, residency_partition, security_classification
            ) VALUES (%s, 'registry', 'SRC-1', '1', 'source-v1', 'extract-v1', %s,
                      's3://raw/source-1', %s, 'owner', 'UK', 'internal')
            """,
            (source_record_id, sha256(b"source-1").digest(), observed_at),
        )
        connection.execute(
            """
            INSERT INTO source_record_processing (
                source_record_id, processing_status, normalization_version, updated_at
            ) VALUES (%s, 'normalized', 'normalization-v1', %s)
            """,
            (source_record_id, observed_at),
        )
        connection.execute(
            """
            INSERT INTO source_company_attribute (
                source_record_id, attribute_type, source_field, raw_value_hash,
                normalized_value, normalization_version, verification_status,
                parsing_status, recorded_at
            ) VALUES
                (%s, 'name', 'legal_name', %s, %s, 'normalization-v1',
                 'not_applicable', 'parsed', %s),
                (%s, 'identifier', 'identifiers[0]', %s, %s, 'normalization-v1',
                 'verified', 'parsed', %s),
                (%s, 'domain', 'domains[0]', %s, %s, 'normalization-v1',
                 'unverified', 'parsed', %s)
            """,
            (
                source_record_id,
                sha256(b"Acme Limited").digest(),
                Jsonb({"diacritic_folded": "acme limited"}),
                observed_at,
                source_record_id,
                sha256(b"12345678").digest(),
                Jsonb(
                    {
                        "identifier_type": "registration_number",
                        "authority": "companies_house",
                        "jurisdiction_code": "GB",
                        "normalized_value": "12345678",
                        "format_valid": True,
                        "verified": True,
                    }
                ),
                observed_at,
                source_record_id,
                sha256(b"acme.example").digest(),
                Jsonb(
                    {
                        "normalized_host": "acme.example",
                        "registrable_domain": "acme.example",
                        "is_shared_service_provider": False,
                    }
                ),
                observed_at,
            ),
        )
        connection.execute(
            """
            INSERT INTO canonical_company (
                company_id, current_entity_version, created_at, updated_at,
                residency_partition, security_classification
            ) VALUES (%s, 1, %s, %s, 'UK', 'internal')
            """,
            (company_id, observed_at, observed_at),
        )
        connection.execute(
            """
            INSERT INTO canonical_company_version (
                company_id, entity_version, preferred_legal_name, jurisdiction_code,
                lifecycle_status, survivorship_ruleset_version, effective_at, recorded_at,
                profile_hash
            ) VALUES (%s, 1, 'Acme Ltd', 'GB', 'active', 'survivorship-v1', %s, %s, %s)
            """,
            (company_id, observed_at, observed_at, sha256(b"profile").digest()),
        )
        connection.execute(
            """
            INSERT INTO company_name (
                company_id, name_type, raw_name, normalized_name, normalization_version,
                is_preferred, valid_from, introducing_entity_version
            ) VALUES (%s, 'legal', 'Acme Ltd', 'acme ltd', 'normalization-v1', true, %s, 1)
            """,
            (company_id, observed_at),
        )
        connection.execute(
            """
            INSERT INTO company_identifier (
                company_id, identifier_type, authority, jurisdiction_code, raw_value,
                normalized_value, verification_status, is_authoritative, valid_from,
                introducing_entity_version
            ) VALUES (%s, 'registration_number', 'companies_house', 'GB', '12345678',
                      '12345678', 'verified', true, %s, 1)
            """,
            (company_id, observed_at),
        )
        before = connection.execute(
            """
            SELECT
                (SELECT count(*) FROM canonical_company),
                (SELECT count(*) FROM canonical_company_version),
                (SELECT count(*) FROM source_company_assignment),
                (SELECT count(*) FROM match_decision)
            """
        ).fetchone()

    store = PostgresBatchStore(database_url)
    run_id = uuid4()
    result = BatchResolutionModule(
        store=store,
        matcher=DuckDBSplinkMatcher(prediction_threshold=0.70),
        clock=lambda: observed_at,
    ).run(
        BatchRunRequest(
            batch_run_id=run_id,
            backend="duckdb",
            artifact_directory=tmp_path,
            ruleset_version="batch-ruleset-v1",
            model_version="splink-fixed-v1",
            threshold_version="batch-thresholds-v1",
            normalization_version="normalization-v1",
            code_version="test-code",
            random_seed=7716,
            assignment_threshold=0.95,
            review_threshold=0.70,
        )
    )

    replay = store.completed_result(run_id)
    assert result.status == "completed"
    assert replay == result
    assert len(result.proposals) == 1
    assert result.proposals[0].proposal_type == "assignment"
    assert result.proposals[0].status == "shadow"
    run_directory = tmp_path / str(run_id)
    assert (run_directory / "manifest.json").is_file()
    assert (run_directory / "records" / "source" / "part-00000.parquet").is_file()
    assert (run_directory / "records" / "company" / "part-00000.parquet").is_file()

    with psycopg.connect(database_url) as connection:
        batch_row = connection.execute(
            "SELECT status, backend, metrics->>'shadow_only' "
            "FROM batch_run WHERE batch_run_id = %s",
            (run_id,),
        ).fetchone()
        proposal_row = connection.execute(
            "SELECT status, proposed_state->>'shadow_only' FROM batch_proposal "
            "WHERE batch_run_id = %s",
            (run_id,),
        ).fetchone()
        after = connection.execute(
            """
            SELECT
                (SELECT count(*) FROM canonical_company),
                (SELECT count(*) FROM canonical_company_version),
                (SELECT count(*) FROM source_company_assignment),
                (SELECT count(*) FROM match_decision)
            """
        ).fetchone()

    assert batch_row == ("completed", "duckdb", "true")
    assert proposal_row == ("shadow", "true")
    assert after == before
