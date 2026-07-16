from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import uvicorn
from anyio import to_thread
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from opensearchpy import AsyncOpenSearch
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response as StarletteResponse

from company_resolver import __version__
from company_resolver.adapters.identity import JwtIdentityVerifier
from company_resolver.adapters.opensearch.search import OpenSearchCandidateIndex
from company_resolver.adapters.postgres.audit import PostgresAuditModule
from company_resolver.adapters.postgres.company_profile import PostgresCompanyProfileReader
from company_resolver.adapters.postgres.relationships import PostgresRelationshipRetrieval
from company_resolver.adapters.postgres.search_enrichment import PostgresSearchEnrichment
from company_resolver.config import Settings, get_settings
from company_resolver.modules.audit import AuditEvent, AuditModule, protected_query_hash
from company_resolver.modules.authorization import (
    AuthenticationFailed,
    AuthorizationDenied,
    AuthorizedScope,
    IdentityVerifier,
    Operation,
    PolicyAuthorization,
    Principal,
    Purpose,
)
from company_resolver.modules.company_profile import CompanyProfileReader
from company_resolver.modules.query_language import QuerySyntaxError
from company_resolver.modules.relationships import (
    CursorCodec,
    InvalidCursor,
    OneHopRequest,
    RelationshipRetrieval,
)
from company_resolver.modules.request_control import (
    InMemoryFixedWindowRateLimiter,
    RateLimitExceeded,
    RequestRateLimiter,
)
from company_resolver.modules.search import (
    CompanySearch,
    CompanySearchModule,
    SearchRequest,
    SearchTimedOut,
    SearchUnavailable,
)

_SEARCH_REQUESTS = Counter("company_search_requests_total", "Company search requests", ("outcome",))
_SEARCH_LATENCY = Histogram("company_search_duration_seconds", "Company search request duration")


class SearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=512)
    limit: int = Field(default=20, ge=1, le=50)


@dataclass(frozen=True, slots=True)
class ApplicationModules:
    identity: IdentityVerifier
    authorization: PolicyAuthorization
    profiles: CompanyProfileReader
    relationships: RelationshipRetrieval
    audit: AuditModule
    search: CompanySearch | None = None
    rate_limiter: RequestRateLimiter = field(default_factory=InMemoryFixedWindowRateLimiter)
    opensearch_client: AsyncOpenSearch | None = None


class TraceMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> StarletteResponse:
        trace_id = request.headers.get("X-Trace-Id") or f"tr_{uuid4().hex}"
        request.state.trace_id = trace_id
        response = await call_next(request)
        response.headers["X-Trace-Id"] = trace_id
        return response


def _default_modules(settings: Settings) -> ApplicationModules:
    client = AsyncOpenSearch(
        hosts=[settings.opensearch_url],
        timeout=max(1, settings.search_timeout_ms / 1000),
        max_retries=2,
        retry_on_timeout=True,
    )
    return ApplicationModules(
        identity=JwtIdentityVerifier(
            public_key=Path(settings.jwt_public_key_path).read_text(),
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
        ),
        authorization=PolicyAuthorization.from_yaml(settings.policy_path),
        profiles=PostgresCompanyProfileReader(settings.database_url),
        relationships=PostgresRelationshipRetrieval(
            settings.database_url,
            CursorCodec(settings.query_hmac_key.encode()),
        ),
        audit=PostgresAuditModule(settings.database_url),
        search=CompanySearchModule(
            index=OpenSearchCandidateIndex(
                client=client,
                alias=settings.opensearch_index_alias,
                timeout_ms=settings.search_timeout_ms,
            ),
            enrichment=PostgresSearchEnrichment(settings.database_url),
            ranking_path=settings.search_ranking_path,
            candidate_limit=settings.search_candidate_limit,
        ),
        rate_limiter=InMemoryFixedWindowRateLimiter(),
        opensearch_client=client,
    )


def create_app(
    *, modules: ApplicationModules | None = None, settings: Settings | None = None
) -> FastAPI:
    runtime_settings = settings or get_settings()
    runtime_modules = modules or _default_modules(runtime_settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
        try:
            yield
        finally:
            if runtime_modules.opensearch_client is not None:
                await runtime_modules.opensearch_client.close()

    application = FastAPI(
        title="Company Entity Resolver",
        version=__version__,
        lifespan=lifespan,
    )
    application.add_middleware(TraceMiddleware)

    async def authenticate(
        authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    ) -> Principal:
        if authorization is None or not authorization.startswith("Bearer "):
            raise AuthenticationFailed("a bearer identity token is required")
        return runtime_modules.identity.verify(authorization.removeprefix("Bearer ").strip())

    async def request_purpose(
        purpose_code: Annotated[str | None, Header(alias="X-Purpose-Code")] = None,
        case_id: Annotated[str | None, Header(alias="X-Case-Id")] = None,
    ) -> Purpose:
        if not purpose_code:
            raise AuthorizationDenied("a purpose code is required")
        return Purpose(code=purpose_code, case_id=case_id)

    def authorize(
        principal: Principal,
        purpose: Purpose,
        operation: Operation,
    ) -> AuthorizedScope:
        return runtime_modules.authorization.authorize(principal, purpose, operation)

    async def audit_access(
        request: Request,
        scope: AuthorizedScope,
        *,
        event_type: str,
        company_id: UUID,
        response_count: int,
        outcome: str,
    ) -> None:
        event = AuditEvent(
            audit_event_id=uuid4(),
            event_type=event_type,
            actor_id=scope.actor_id,
            purpose_code=scope.purpose.code,
            case_id=scope.purpose.case_id,
            trace_id=request.state.trace_id,
            protected_event={
                "company_id": str(company_id),
                "mandatory_filters": {
                    "classification_ceiling": scope.classification_ceiling.name,
                    "residency_partitions": sorted(scope.residency_partitions),
                    "source_systems": sorted(scope.allowed_source_systems),
                },
                "response_count": response_count,
                "scope_id": scope.scope_id,
                "status": outcome,
            },
            occurred_at=runtime_settings_time(),
        )
        await to_thread.run_sync(runtime_modules.audit.record, event)

    async def live() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    async def ready() -> dict[str, str]:
        if runtime_modules.search is not None and not await runtime_modules.search.ready():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="search projection is unavailable",
            )
        return {"status": "ready"}

    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    async def company_search(
        body: SearchBody,
        request: Request,
        principal: Annotated[Principal, Depends(authenticate)],
        purpose: Annotated[Purpose, Depends(request_purpose)],
    ) -> dict[str, object]:
        scope = authorize(principal, purpose, Operation.SEARCH)
        runtime_modules.rate_limiter.check(
            f"search:{scope.actor_id}",
            limit=runtime_settings.search_rate_limit_per_minute,
        )
        if runtime_modules.search is None:
            raise SearchUnavailable("company search is not configured")
        with _SEARCH_LATENCY.time():
            response = await runtime_modules.search.search(
                SearchRequest(query=body.query, limit=body.limit), scope
            )
        event = AuditEvent(
            audit_event_id=uuid4(),
            event_type="company.search",
            actor_id=scope.actor_id,
            purpose_code=scope.purpose.code,
            case_id=scope.purpose.case_id,
            trace_id=request.state.trace_id,
            protected_event={
                "query_hash": protected_query_hash(
                    normalized_query=response.normalized_query,
                    hmac_key=runtime_settings.query_hmac_key.encode(),
                ),
                "query_class": response.query_class,
                "mandatory_filters": {
                    "classification_ceiling": scope.classification_ceiling.name,
                    "residency_partitions": sorted(scope.residency_partitions),
                    "source_systems": sorted(scope.allowed_source_systems),
                },
                "returned_company_ids": [str(item.company_id) for item in response.results],
                "response_count": len(response.results),
                "scope_id": scope.scope_id,
                "status": "ok",
            },
            occurred_at=runtime_settings_time(),
        )
        await to_thread.run_sync(runtime_modules.audit.record, event)
        _SEARCH_REQUESTS.labels(outcome="ok").inc()
        return {
            "query_id": f"qry_{uuid4().hex}",
            "trace_id": request.state.trace_id,
            "query_class": response.query_class,
            "ranking_version": response.ranking_version,
            "candidate_count": response.candidate_count,
            "total": len(response.results),
            "took_ms": response.took_ms,
            "results": [
                {
                    **asdict(item),
                    "company_id": str(item.company_id),
                    "freshness_seconds": max(
                        0,
                        int((runtime_settings_time() - item.indexed_at).total_seconds()),
                    ),
                }
                for item in response.results
            ],
        }

    async def company_profile(
        company_id: UUID,
        request: Request,
        principal: Annotated[Principal, Depends(authenticate)],
        purpose: Annotated[Purpose, Depends(request_purpose)],
    ) -> dict[str, object]:
        scope = authorize(principal, purpose, Operation.PROFILE)
        detail = await to_thread.run_sync(runtime_modules.profiles.get, company_id, scope)
        if detail is None:
            await audit_access(
                request,
                scope,
                event_type="company.profile",
                company_id=company_id,
                response_count=0,
                outcome="not_found",
            )
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="company not found")
        await audit_access(
            request,
            scope,
            event_type="company.profile",
            company_id=company_id,
            response_count=1,
            outcome="ok",
        )
        return {
            "company_id": str(detail.company_id),
            "entity_version": detail.entity_version,
            "preferred_name": detail.preferred_legal_name,
            "jurisdiction": detail.jurisdiction_code,
            "legal_form": detail.legal_form_code,
            "status": detail.lifecycle_status,
            "residency_partition": detail.residency_partition,
            "security_classification": detail.security_classification,
            "resolution_confidence": {"band": detail.resolution_confidence_band},
            "names": [asdict(value) for value in detail.names],
            "identifiers": [asdict(value) for value in detail.identifiers],
            "domains": list(detail.domains),
            "addresses": list(detail.addresses),
            "updated_at": detail.updated_at,
        }

    async def source_records(
        company_id: UUID,
        request: Request,
        principal: Annotated[Principal, Depends(authenticate)],
        purpose: Annotated[Purpose, Depends(request_purpose)],
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> dict[str, object]:
        scope = authorize(principal, purpose, Operation.PROFILE)
        records = await to_thread.run_sync(
            partial(runtime_modules.profiles.source_records, company_id, scope, limit=limit)
        )
        await audit_access(
            request,
            scope,
            event_type="company.source_records",
            company_id=company_id,
            response_count=len(records),
            outcome="ok",
        )
        return {"items": [asdict(record) for record in records], "next_cursor": None}

    async def decision_history(
        company_id: UUID,
        request: Request,
        principal: Annotated[Principal, Depends(authenticate)],
        purpose: Annotated[Purpose, Depends(request_purpose)],
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> dict[str, object]:
        scope = authorize(principal, purpose, Operation.PROFILE)
        decisions = await to_thread.run_sync(
            partial(runtime_modules.profiles.decision_history, company_id, scope, limit=limit)
        )
        await audit_access(
            request,
            scope,
            event_type="company.decision_history",
            company_id=company_id,
            response_count=len(decisions),
            outcome="ok",
        )
        return {"items": [asdict(decision) for decision in decisions]}

    async def relationships(
        company_id: UUID,
        request: Request,
        principal: Annotated[Principal, Depends(authenticate)],
        purpose: Annotated[Purpose, Depends(request_purpose)],
        depth: Annotated[int, Query(ge=1)] = 1,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: str | None = None,
        relationship_type: str | None = None,
    ) -> dict[str, object]:
        scope = authorize(principal, purpose, Operation.RELATIONSHIPS)
        page = await to_thread.run_sync(
            runtime_modules.relationships.retrieve,
            company_id,
            OneHopRequest(
                depth=depth,
                limit=limit,
                cursor=cursor,
                relationship_types=frozenset(
                    item.strip() for item in (relationship_type or "").split(",") if item.strip()
                ),
            ),
            scope,
        )
        await audit_access(
            request,
            scope,
            event_type="company.relationships",
            company_id=company_id,
            response_count=len(page.items),
            outcome="ok",
        )
        return {
            "items": [
                {
                    **asdict(item),
                    "target_id": str(item.target_id),
                    "direction": item.direction.value,
                }
                for item in page.items
            ],
            "next_cursor": page.next_cursor,
            "depth": 1,
        }

    async def authentication_error(request: Request, error: Exception) -> JSONResponse:
        del request
        if not isinstance(error, AuthenticationFailed):
            raise error
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"code": "AUTHENTICATION_FAILED", "detail": str(error)},
            headers={"WWW-Authenticate": "Bearer"},
        )

    async def authorization_error(request: Request, error: Exception) -> JSONResponse:
        del request
        if not isinstance(error, AuthorizationDenied):
            raise error
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"code": "AUTHORIZATION_DENIED", "detail": str(error)},
        )

    async def cursor_error(request: Request, error: Exception) -> JSONResponse:
        del request
        if not isinstance(error, InvalidCursor):
            raise error
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"code": "INVALID_CURSOR", "detail": str(error)},
        )

    async def query_error(request: Request, error: Exception) -> JSONResponse:
        del request
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"code": "INVALID_QUERY", "detail": str(error)},
        )

    async def rate_limit_error(request: Request, error: Exception) -> JSONResponse:
        del request
        assert isinstance(error, RateLimitExceeded)
        _SEARCH_REQUESTS.labels(outcome="rate_limited").inc()
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"code": "RATE_LIMITED", "detail": str(error)},
            headers={"Retry-After": str(error.retry_after_seconds)},
        )

    async def search_dependency_error(request: Request, error: Exception) -> JSONResponse:
        del request
        _SEARCH_REQUESTS.labels(outcome="unavailable").inc()
        code = "SEARCH_TIMEOUT" if isinstance(error, SearchTimedOut) else "SEARCH_UNAVAILABLE"
        status_code = (
            status.HTTP_504_GATEWAY_TIMEOUT
            if isinstance(error, SearchTimedOut)
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        return JSONResponse(status_code=status_code, content={"code": code, "detail": str(error)})

    application.add_exception_handler(AuthenticationFailed, authentication_error)
    application.add_exception_handler(AuthorizationDenied, authorization_error)
    application.add_exception_handler(InvalidCursor, cursor_error)
    application.add_exception_handler(QuerySyntaxError, query_error)
    application.add_exception_handler(RateLimitExceeded, rate_limit_error)
    application.add_exception_handler(SearchUnavailable, search_dependency_error)
    application.add_exception_handler(SearchTimedOut, search_dependency_error)
    application.add_api_route("/internal/health/live", live, methods=["GET"])
    application.add_api_route("/internal/health/ready", ready, methods=["GET"])
    application.add_api_route("/internal/metrics", metrics, methods=["GET"])
    application.add_api_route("/v1/companies:search", company_search, methods=["POST"])
    application.add_api_route("/v1/companies/{company_id}", company_profile, methods=["GET"])
    application.add_api_route(
        "/v1/companies/{company_id}/source-records", source_records, methods=["GET"]
    )
    application.add_api_route(
        "/v1/companies/{company_id}/decision-history", decision_history, methods=["GET"]
    )
    application.add_api_route(
        "/v1/companies/{company_id}/relationships", relationships, methods=["GET"]
    )
    return application


def runtime_settings_time() -> datetime:
    return datetime.now(UTC)


app = create_app()


def main() -> None:
    settings = get_settings()
    uvicorn.run(
        "company_resolver.entrypoints.api:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=settings.app_env == "development",
    )
