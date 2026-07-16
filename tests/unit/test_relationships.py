from uuid import uuid4

import pytest

from company_resolver.modules.relationships import (
    CursorCodec,
    InvalidCursor,
    OneHopRequest,
)


def test_relationship_request_enforces_depth_and_page_size() -> None:
    with pytest.raises(ValueError, match="depth"):
        OneHopRequest(depth=2, limit=10)
    with pytest.raises(ValueError, match="limit"):
        OneHopRequest(depth=1, limit=101)


def test_cursor_is_bound_to_company_and_authorization_scope() -> None:
    codec = CursorCodec(b"relationship-test-key")
    company_id = uuid4()
    token = codec.encode(company_id=company_id, scope_id="scope-a", sort_key="record:account:1")

    assert codec.decode(token, company_id=company_id, scope_id="scope-a") == "record:account:1"
    with pytest.raises(InvalidCursor):
        codec.decode(token, company_id=company_id, scope_id="scope-b")
    with pytest.raises(InvalidCursor):
        codec.decode(token + "x", company_id=company_id, scope_id="scope-a")
