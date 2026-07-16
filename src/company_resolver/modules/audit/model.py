import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID


class UnsafeAuditEvent(ValueError):
    pass


_PROHIBITED_KEYS = frozenset(
    {"raw_query", "raw_payload", "password", "secret", "token", "authorization"}
)


def protected_query_hash(*, normalized_query: str, hmac_key: bytes) -> str:
    if not normalized_query or not hmac_key:
        raise ValueError("normalized query and HMAC key are required")
    return hmac.new(hmac_key, normalized_query.encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True, slots=True)
class AuditEvent:
    audit_event_id: UUID
    event_type: str
    actor_id: str
    purpose_code: str | None
    case_id: str | None
    trace_id: str
    protected_event: dict[str, object]
    occurred_at: datetime

    def __post_init__(self) -> None:
        if not self.event_type or not self.actor_id or not self.trace_id:
            raise UnsafeAuditEvent("audit event identity fields are required")
        prohibited = _PROHIBITED_KEYS.intersection(key.casefold() for key in self.protected_event)
        if prohibited:
            joined = ", ".join(sorted(prohibited))
            raise UnsafeAuditEvent(f"audit event contains prohibited fields: {joined}")


@dataclass(frozen=True, slots=True)
class AuditReceipt:
    audit_event_id: UUID
    recorded_at: datetime


class AuditModule(Protocol):
    def record(self, event: AuditEvent) -> AuditReceipt: ...
