import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from company_resolver.modules.authorization import AuthorizedScope


class InvalidCursor(ValueError):
    pass


class Direction(StrEnum):
    OUTGOING = "outgoing"
    INCOMING = "incoming"
    RELATED = "related"


@dataclass(frozen=True, slots=True)
class OneHopRequest:
    depth: int = 1
    limit: int = 50
    cursor: str | None = None
    relationship_types: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.depth != 1:
            raise ValueError("relationship depth must be exactly 1")
        if self.limit < 1 or self.limit > 100:
            raise ValueError("relationship limit must be between 1 and 100")


@dataclass(frozen=True, slots=True)
class RelationshipItem:
    target_kind: str
    target_id: UUID
    relationship_type: str
    direction: Direction
    display_name: str
    confidence_band: str
    summary: dict[str, object]
    sort_key: str


@dataclass(frozen=True, slots=True)
class RelationshipPage:
    items: tuple[RelationshipItem, ...]
    next_cursor: str | None


class CursorCodec:
    def __init__(self, key: bytes) -> None:
        if not key:
            raise ValueError("cursor signing key is required")
        self._key = key

    def encode(self, *, company_id: UUID, scope_id: str, sort_key: str) -> str:
        body = json.dumps(
            {
                "company_id": str(company_id),
                "scope_id": scope_id,
                "sort_key": sort_key,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        signature = hmac.new(self._key, body, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(body + signature).decode().rstrip("=")

    def decode(self, token: str, *, company_id: UUID, scope_id: str) -> str:
        try:
            padded = token + "=" * (-len(token) % 4)
            decoded = base64.urlsafe_b64decode(padded.encode())
            body, signature = decoded[:-32], decoded[-32:]
            expected = hmac.new(self._key, body, hashlib.sha256).digest()
            if not hmac.compare_digest(signature, expected):
                raise InvalidCursor("relationship cursor signature is invalid")
            payload = json.loads(body)
            if payload["company_id"] != str(company_id) or payload["scope_id"] != scope_id:
                raise InvalidCursor("relationship cursor scope is invalid")
            sort_key = payload["sort_key"]
            if not isinstance(sort_key, str) or not sort_key:
                raise InvalidCursor("relationship cursor value is invalid")
            return sort_key
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            if isinstance(error, InvalidCursor):
                raise
            raise InvalidCursor("relationship cursor is invalid") from error


class RelationshipRetrieval(Protocol):
    def retrieve(
        self,
        company_id: UUID,
        request: OneHopRequest,
        scope: AuthorizedScope,
    ) -> RelationshipPage: ...
