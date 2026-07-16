# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import jwt
from fastapi.testclient import TestClient

from company_resolver.adapters.identity.jwt_verifier import JwtIdentityVerifier
from company_resolver.config import Settings
from company_resolver.entrypoints.api import ApplicationModules, create_app
from company_resolver.modules.audit import AuditEvent, AuditReceipt
from company_resolver.modules.authorization import AuthorizedScope, PolicyAuthorization
from company_resolver.modules.company_profile import (
    CompanyDetail,
    DecisionSummary,
    SourceRecordSummary,
)
from company_resolver.modules.relationships import (
    OneHopRequest,
    RelationshipPage,
)
from company_resolver.modules.search import SearchRequest, SearchResponse, SearchResult


class FakeProfileReader:
    def __init__(self, detail: CompanyDetail) -> None:
        self._detail = detail

    def get(self, company_id: UUID, scope: AuthorizedScope) -> CompanyDetail | None:
        return self._detail

    def source_records(
        self, company_id: UUID, scope: AuthorizedScope, *, limit: int = 50
    ) -> tuple[SourceRecordSummary, ...]:
        return ()

    def decision_history(
        self, company_id: UUID, scope: AuthorizedScope, *, limit: int = 100
    ) -> tuple[DecisionSummary, ...]:
        return ()


class FakeRelationships:
    def retrieve(
        self, company_id: UUID, request: OneHopRequest, scope: AuthorizedScope
    ) -> RelationshipPage:
        return RelationshipPage(items=(), next_cursor=None)


class CollectingAudit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> AuditReceipt:
        self.events.append(event)
        return AuditReceipt(audit_event_id=event.audit_event_id, recorded_at=event.occurred_at)


def _token() -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": "analyst-1",
            "iss": "company-resolver-local",
            "aud": "company-resolver",
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "roles": ["search_analyst"],
            "residency_partitions": ["UK"],
            "classification_ceiling": "INTERNAL",
            "purposes": ["CUSTOMER_SERVICE"],
            "source_systems": ["registry"],
        },
        Path(".local/keys/dev-private.pem").read_text(),
        algorithm="EdDSA",
    )


def test_profile_endpoint_requires_identity_and_emits_audit() -> None:
    company_id = uuid4()
    audit = CollectingAudit()
    detail = CompanyDetail(
        company_id=company_id,
        entity_version=3,
        preferred_legal_name="ACME Bank plc",
        jurisdiction_code="GB",
        legal_form_code="PLC",
        lifecycle_status="active",
        residency_partition="UK",
        security_classification="INTERNAL",
        names=(),
        identifiers=(),
        domains=(),
        addresses=(),
        resolution_confidence_band="exact",
        updated_at=datetime.now(UTC),
    )
    modules = ApplicationModules(
        identity=JwtIdentityVerifier(
            public_key=Path(".local/keys/dev-public.pem").read_text(),
            issuer="company-resolver-local",
            audience="company-resolver",
        ),
        authorization=PolicyAuthorization.from_yaml(Path("config/policy/local-policy.yaml")),
        profiles=FakeProfileReader(detail),
        relationships=FakeRelationships(),
        audit=audit,
    )
    client = TestClient(create_app(modules=modules))

    unauthorized = client.get(f"/v1/companies/{company_id}")
    response = client.get(
        f"/v1/companies/{company_id}",
        headers={
            "Authorization": f"Bearer {_token()}",
            "X-Purpose-Code": "CUSTOMER_SERVICE",
        },
    )

    assert unauthorized.status_code == 401
    assert response.status_code == 200
    assert response.json()["preferred_name"] == "ACME Bank plc"
    assert response.headers["X-Trace-Id"]
    assert len(audit.events) == 1


class FakeSearch:
    def __init__(self, company_id: UUID) -> None:
        self.company_id = company_id

    async def ready(self) -> bool:
        return True

    async def search(
        self, request: SearchRequest, scope: AuthorizedScope
    ) -> SearchResponse:
        del scope
        now = datetime.now(UTC)
        return SearchResponse(
            normalized_query=request.query.casefold(),
            query_class="free_text",
            ranking_version="search-ranking-v1",
            results=(
                SearchResult(
                    company_id=self.company_id,
                    preferred_name="ACME Bank plc",
                    jurisdiction="GB",
                    legal_form="PLC",
                    status="active",
                    search_score=12.5,
                    resolution_confidence=0.99,
                    confidence_band="exact",
                    matched_fields=("preferred_name",),
                    updated_at=now,
                    indexed_at=now,
                    freshness_seconds=0.0,
                    entity_version=3,
                    projection_version="company-search-v1",
                    index_version="company-search-v1-test",
                ),
            ),
            candidate_count=1,
            stale_candidate_count=0,
            candidate_limit_reached=False,
            took_ms=1.0,
        )


def test_search_endpoint_audits_hash_and_rate_limits() -> None:
    company_id = uuid4()
    audit = CollectingAudit()
    detail = CompanyDetail(
        company_id=company_id,
        entity_version=3,
        preferred_legal_name="ACME Bank plc",
        jurisdiction_code="GB",
        legal_form_code="PLC",
        lifecycle_status="active",
        residency_partition="UK",
        security_classification="INTERNAL",
        names=(),
        identifiers=(),
        domains=(),
        addresses=(),
        resolution_confidence_band="exact",
        updated_at=datetime.now(UTC),
    )
    modules = ApplicationModules(
        identity=JwtIdentityVerifier(
            public_key=Path(".local/keys/dev-public.pem").read_text(),
            issuer="company-resolver-local",
            audience="company-resolver",
        ),
        authorization=PolicyAuthorization.from_yaml(Path("config/policy/local-policy.yaml")),
        profiles=FakeProfileReader(detail),
        relationships=FakeRelationships(),
        audit=audit,
        search=FakeSearch(company_id),
    )
    settings = Settings(search_rate_limit_per_minute=1, query_hmac_key="unit-test-hmac")
    client = TestClient(create_app(modules=modules, settings=settings))
    headers = {
        "Authorization": f"Bearer {_token()}",
        "X-Purpose-Code": "CUSTOMER_SERVICE",
    }

    response = client.post(
        "/v1/companies:search", json={"query": "Acme", "limit": 1}, headers=headers
    )
    limited = client.post(
        "/v1/companies:search", json={"query": "Acme", "limit": 1}, headers=headers
    )

    assert response.status_code == 200
    assert response.json()["results"][0]["search_score"] == 12.5
    assert limited.status_code == 429
    assert audit.events[0].protected_event["query_hash"]
    assert "raw_query" not in audit.events[0].protected_event
