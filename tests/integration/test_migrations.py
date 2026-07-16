import psycopg
import pytest

pytestmark = pytest.mark.integration


REQUIRED_EXTENSIONS = {"pgcrypto", "btree_gist", "pg_trgm"}
REQUIRED_TABLES = {
    "source_record",
    "source_record_processing",
    "source_company_attribute",
    "ingestion_idempotency",
    "canonical_company",
    "canonical_company_version",
    "company_name",
    "company_identifier",
    "company_address",
    "company_domain",
    "company_phone",
    "match_decision",
    "match_feature_evidence",
    "source_company_assignment",
    "company_cannot_link",
    "source_company_cannot_link",
    "assignment_pin",
    "steward_review",
    "steward_review_candidate",
    "entity_operation",
    "entity_operation_target",
    "entity_operation_assignment",
    "entity_operation_approval",
    "company_relationship",
    "related_record",
    "related_record_link",
    "outbox_event",
    "outbox_delivery",
    "processed_event",
    "consumer_checkpoint",
    "projection_state",
    "dead_letter_event",
    "batch_run",
    "batch_proposal",
    "audit_outbox",
    "audit_archive_checkpoint",
}


def test_clean_migration_creates_complete_authoritative_schema(
    migrated_database_url: str,
) -> None:
    with psycopg.connect(migrated_database_url) as connection:
        extensions = {
            row[0]
            for row in connection.execute(
                "SELECT extname FROM pg_extension WHERE extname = ANY(%s)",
                (list(REQUIRED_EXTENSIONS),),
            )
        }
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            )
        }

    assert extensions == REQUIRED_EXTENSIONS
    assert tables >= REQUIRED_TABLES
