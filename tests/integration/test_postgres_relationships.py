from datetime import UTC, datetime
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from company_resolver.adapters.postgres.relationships import PostgresRelationshipRetrieval
from company_resolver.modules.authorization import (
    AuthorizedScope,
    Classification,
    Purpose,
)
from company_resolver.modules.relationships import CursorCodec, OneHopRequest

pytestmark = pytest.mark.integration


def _company(connection: psycopg.Connection[tuple[object, ...]], name: str, residency: str) -> UUID:
    company_id = uuid4()
    now = datetime.now(UTC)
    connection.execute(
        """
        INSERT INTO canonical_company (
            company_id, current_entity_version, created_at, updated_at,
            residency_partition, security_classification
        ) VALUES (%s, 1, %s, %s, %s, 'INTERNAL')
        """,
        (company_id, now, now, residency),
    )
    connection.execute(
        """
        INSERT INTO canonical_company_version (
            company_id, entity_version, preferred_legal_name, lifecycle_status,
            survivorship_ruleset_version, effective_at, recorded_at, profile_hash
        ) VALUES (%s, 1, %s, 'active', 'test-v1', %s, %s, %s)
        """,
        (company_id, name, now, now, b"profile"),
    )
    return company_id


def test_retrieves_only_authorized_one_hop_items_with_cursor(database_url: str) -> None:
    with psycopg.connect(database_url) as connection:
        subject = _company(connection, "ACME Bank plc", "UK")
        parent = _company(connection, "ACME Holdings plc", "UK")
        foreign = _company(connection, "ACME Europe SA", "EU")
        connection.execute(
            """
            INSERT INTO company_relationship (
                from_company_id, to_company_id, relationship_type, confidence_band,
                residency_partition, security_classification
            ) VALUES (%s, %s, 'PARENT', 'exact', 'UK', 'INTERNAL')
            """,
            (subject, parent),
        )
        connection.execute(
            """
            INSERT INTO company_relationship (
                from_company_id, to_company_id, relationship_type, confidence_band,
                residency_partition, security_classification
            ) VALUES (%s, %s, 'SUBSIDIARY', 'strong', 'EU', 'INTERNAL')
            """,
            (subject, foreign),
        )
        account_id = uuid4()
        case_id = uuid4()
        connection.execute(
            """
            INSERT INTO related_record (
                related_record_id, record_type, source_system, source_native_key,
                summary, residency_partition, security_classification, created_at
            ) VALUES
                (%s, 'account', 'core', 'A-1', %s, 'UK', 'INTERNAL', %s),
                (%s, 'case', 'aml', 'C-1', %s, 'UK', 'RESTRICTED', %s)
            """,
            (
                account_id,
                Jsonb({"display": "Operating account"}),
                datetime.now(UTC),
                case_id,
                Jsonb({"display": "Restricted case"}),
                datetime.now(UTC),
            ),
        )
        connection.execute(
            """
            INSERT INTO related_record_link (
                company_id, related_record_id, relationship_type,
                confidence_band, created_at
            ) VALUES
                (%s, %s, 'OWNS', 'exact', %s),
                (%s, %s, 'SUBJECT_OF', 'exact', %s)
            """,
            (subject, account_id, datetime.now(UTC), subject, case_id, datetime.now(UTC)),
        )

    scope = AuthorizedScope(
        actor_id="analyst-1",
        purpose=Purpose(code="CUSTOMER_SERVICE", case_id=None),
        residency_partitions=frozenset({"UK"}),
        classification_ceiling=Classification.INTERNAL,
        allowed_source_systems=frozenset({"core"}),
        allowed_search_fields=frozenset(),
        allowed_related_record_types=frozenset({"account"}),
        max_results=20,
        max_relationship_page_size=25,
        dual_control_required=False,
        scope_id="scope-uk-internal",
    )
    retrieval = PostgresRelationshipRetrieval(database_url, CursorCodec(b"relationship-test-key"))

    first = retrieval.retrieve(subject, OneHopRequest(limit=1), scope)
    second = retrieval.retrieve(subject, OneHopRequest(limit=1, cursor=first.next_cursor), scope)

    items = (*first.items, *second.items)
    assert len(items) == 2
    assert {item.display_name for item in items} == {
        "ACME Holdings plc",
        "Operating account",
    }
    assert second.next_cursor is None
