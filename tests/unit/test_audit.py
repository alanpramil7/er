from datetime import UTC, datetime
from uuid import uuid4

import pytest

from company_resolver.modules.audit import AuditEvent, UnsafeAuditEvent, protected_query_hash


def test_query_hash_is_stable_and_does_not_return_plaintext() -> None:
    digest = protected_query_hash(
        normalized_query='name:"acme bank" country:GB',
        hmac_key=b"local-test-key",
    )

    assert digest == protected_query_hash(
        normalized_query='name:"acme bank" country:GB',
        hmac_key=b"local-test-key",
    )
    assert "acme" not in digest
    assert len(digest) == 64


def test_audit_event_rejects_raw_sensitive_fields() -> None:
    with pytest.raises(UnsafeAuditEvent, match="raw_query"):
        AuditEvent(
            audit_event_id=uuid4(),
            event_type="company.search",
            actor_id="analyst-1",
            purpose_code="CUSTOMER_SERVICE",
            case_id=None,
            trace_id="trace-1",
            protected_event={"raw_query": "acme bank"},
            occurred_at=datetime.now(UTC),
        )
