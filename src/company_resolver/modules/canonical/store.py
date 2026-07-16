from typing import Protocol
from uuid import UUID

from company_resolver.domain.model import (
    CommitResult,
    CompanySnapshot,
    Idempotency,
    OutboxEvent,
    ResolutionPlan,
    SourceRecord,
    StewardshipApproval,
    StewardshipOperationRequest,
)


class CanonicalStore(Protocol):
    """Authoritative transaction boundary for canonical identity changes."""

    def record_source(self, record: SourceRecord, idempotency: Idempotency) -> SourceRecord: ...

    def commit(self, plan: ResolutionPlan, idempotency: Idempotency) -> CommitResult: ...

    def snapshot(self, company_id: UUID) -> CompanySnapshot: ...

    def unpublished_events(self, *, limit: int = 100) -> tuple[OutboxEvent, ...]: ...

    def request_operation(self, request: StewardshipOperationRequest) -> None: ...

    def approve_operation(self, approval: StewardshipApproval) -> None: ...
