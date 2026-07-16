from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import Protocol


class AuthenticationFailed(ValueError):
    pass


class AuthorizationDenied(PermissionError):
    pass


class Classification(IntEnum):
    PUBLIC = 0
    INTERNAL = 1
    CONFIDENTIAL = 2
    RESTRICTED = 3


class Operation(StrEnum):
    SEARCH = "search"
    PROFILE = "profile"
    RELATIONSHIPS = "relationships"
    STEWARD_REVIEW = "steward_review"
    STEWARD_REQUEST = "steward_request"
    STEWARD_APPROVE = "steward_approve"
    AUDIT_READ = "audit_read"
    OPERATE = "operate"


@dataclass(frozen=True, slots=True)
class Principal:
    actor_id: str
    roles: frozenset[str]
    residency_partitions: frozenset[str]
    classification_ceiling: Classification
    permitted_purposes: frozenset[str]
    source_systems: frozenset[str]

    def __post_init__(self) -> None:
        if not self.actor_id or not self.roles or not self.residency_partitions:
            raise AuthenticationFailed("identity claims are incomplete")


class IdentityVerifier(Protocol):
    def verify(self, token: str) -> Principal: ...


@dataclass(frozen=True, slots=True)
class Purpose:
    code: str
    case_id: str | None


@dataclass(frozen=True, slots=True)
class AuthorizedScope:
    actor_id: str
    purpose: Purpose
    residency_partitions: frozenset[str]
    classification_ceiling: Classification
    allowed_source_systems: frozenset[str]
    allowed_search_fields: frozenset[str]
    allowed_related_record_types: frozenset[str]
    max_results: int
    max_relationship_page_size: int
    dual_control_required: bool
    scope_id: str
