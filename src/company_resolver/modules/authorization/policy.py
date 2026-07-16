import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml

from company_resolver.modules.authorization.model import (
    AuthorizationDenied,
    AuthorizedScope,
    Operation,
    Principal,
    Purpose,
)


@dataclass(frozen=True, slots=True)
class _RolePolicy:
    operations: frozenset[Operation]
    purposes: frozenset[str]
    search_fields: frozenset[str]
    related_record_types: frozenset[str]
    max_results: int
    max_relationship_page_size: int
    dual_control_operations: frozenset[Operation]


class PolicyAuthorization:
    def __init__(self, version: str, roles: dict[str, _RolePolicy]) -> None:
        self._version = version
        self._roles = roles

    @classmethod
    def from_yaml(cls, path: Path) -> "PolicyAuthorization":
        document = cast(dict[str, Any], yaml.safe_load(path.read_text()))
        version = str(document.get("version", "")).strip()
        raw_roles = cast(dict[str, dict[str, Any]], document.get("roles", {}))
        if not version or not raw_roles:
            raise ValueError("policy version and roles are required")
        roles: dict[str, _RolePolicy] = {}
        for name, raw in raw_roles.items():
            roles[name] = _RolePolicy(
                operations=frozenset(Operation(value) for value in raw.get("operations", [])),
                purposes=frozenset(str(value) for value in raw.get("purposes", [])),
                search_fields=frozenset(str(value) for value in raw.get("search_fields", [])),
                related_record_types=frozenset(
                    str(value) for value in raw.get("related_record_types", [])
                ),
                max_results=int(raw.get("max_results", 0)),
                max_relationship_page_size=int(raw.get("max_relationship_page_size", 0)),
                dual_control_operations=frozenset(
                    Operation(value) for value in raw.get("dual_control_operations", [])
                ),
            )
        return cls(version=version, roles=roles)

    def authorize(
        self,
        principal: Principal,
        purpose: Purpose,
        operation: Operation,
    ) -> AuthorizedScope:
        applicable = tuple(
            self._roles[role]
            for role in principal.roles
            if role in self._roles
            and operation in self._roles[role].operations
            and purpose.code in self._roles[role].purposes
        )
        if not applicable or purpose.code not in principal.permitted_purposes:
            raise AuthorizationDenied("operation or purpose is not authorized")
        if purpose.code.endswith("INVESTIGATION") and not purpose.case_id:
            raise AuthorizationDenied("an investigation purpose requires a case ID")

        search_fields = frozenset(field for policy in applicable for field in policy.search_fields)
        related_types = frozenset(
            record_type for policy in applicable for record_type in policy.related_record_types
        )
        max_results = max(policy.max_results for policy in applicable)
        max_relationship_page_size = max(policy.max_relationship_page_size for policy in applicable)
        dual_control_required = any(
            operation in policy.dual_control_operations for policy in applicable
        )
        if not principal.residency_partitions:
            raise AuthorizationDenied("no residency partition is authorized")

        scope_document: dict[str, object] = {
            "actor": principal.actor_id,
            "case_id": purpose.case_id,
            "classification": principal.classification_ceiling.name,
            "dual_control_required": dual_control_required,
            "fields": sorted(search_fields),
            "max_relationship_page_size": max_relationship_page_size,
            "max_results": max_results,
            "operation": operation.value,
            "policy": self._version,
            "purpose": purpose.code,
            "residency": sorted(principal.residency_partitions),
            "sources": sorted(principal.source_systems),
            "types": sorted(related_types),
        }
        scope_id = hashlib.sha256(
            json.dumps(scope_document, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return AuthorizedScope(
            actor_id=principal.actor_id,
            purpose=purpose,
            residency_partitions=principal.residency_partitions,
            classification_ceiling=principal.classification_ceiling,
            allowed_source_systems=principal.source_systems,
            allowed_search_fields=search_fields,
            allowed_related_record_types=related_types,
            max_results=max_results,
            max_relationship_page_size=max_relationship_page_size,
            dual_control_required=dual_control_required,
            scope_id=scope_id,
        )
