from pathlib import Path

import pytest

from company_resolver.modules.authorization import (
    AuthorizationDenied,
    Classification,
    Operation,
    PolicyAuthorization,
    Principal,
    Purpose,
)

POLICY = """
version: local-policy-v1
roles:
  analyst:
    operations: [search, profile, relationships]
    purposes: [CUSTOMER_SERVICE]
    search_fields: [name, alias, reg, lei, domain, country, address, status]
    related_record_types: [account]
    max_results: 20
    max_relationship_page_size: 25
  aml_investigator:
    operations: [search, profile, relationships]
    purposes: [AML_INVESTIGATION]
    search_fields:
      [name, alias, reg, lei, domain, country, address, status, source,
       related_type, updated_after]
    related_record_types: [account, case, document, counterparty]
    max_results: 50
    max_relationship_page_size: 100
"""


def _policy(tmp_path: Path) -> PolicyAuthorization:
    path = tmp_path / "policy.yaml"
    path.write_text(POLICY)
    return PolicyAuthorization.from_yaml(path)


def test_authorization_returns_mandatory_scope(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    principal = Principal(
        actor_id="investigator-1",
        roles=frozenset({"aml_investigator"}),
        residency_partitions=frozenset({"UK"}),
        classification_ceiling=Classification.RESTRICTED,
        permitted_purposes=frozenset({"AML_INVESTIGATION"}),
        source_systems=frozenset({"kyc", "registry"}),
    )

    scope = policy.authorize(
        principal,
        Purpose(code="AML_INVESTIGATION", case_id="CASE-123"),
        Operation.SEARCH,
    )

    assert scope.residency_partitions == frozenset({"UK"})
    assert scope.classification_ceiling is Classification.RESTRICTED
    assert scope.allowed_source_systems == frozenset({"kyc", "registry"})
    assert scope.max_results == 50
    assert "updated_after" in scope.allowed_search_fields


def test_rejects_unapproved_purpose_and_missing_case(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    principal = Principal(
        actor_id="analyst-1",
        roles=frozenset({"analyst"}),
        residency_partitions=frozenset({"UK"}),
        classification_ceiling=Classification.INTERNAL,
        permitted_purposes=frozenset({"CUSTOMER_SERVICE"}),
        source_systems=frozenset({"crm"}),
    )

    with pytest.raises(AuthorizationDenied):
        policy.authorize(
            principal,
            Purpose(code="AML_INVESTIGATION", case_id="CASE-1"),
            Operation.SEARCH,
        )
    with pytest.raises(AuthorizationDenied, match="case ID"):
        policy.authorize(
            Principal(
                actor_id="investigator-1",
                roles=frozenset({"aml_investigator"}),
                residency_partitions=frozenset({"UK"}),
                classification_ceiling=Classification.CONFIDENTIAL,
                permitted_purposes=frozenset({"AML_INVESTIGATION"}),
                source_systems=frozenset({"kyc"}),
            ),
            Purpose(code="AML_INVESTIGATION", case_id=None),
            Operation.SEARCH,
        )


def test_cannot_gain_permissions_by_combining_unknown_role(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    principal = Principal(
        actor_id="unknown-1",
        roles=frozenset({"unknown"}),
        residency_partitions=frozenset({"UK"}),
        classification_ceiling=Classification.INTERNAL,
        permitted_purposes=frozenset({"CUSTOMER_SERVICE"}),
        source_systems=frozenset(),
    )

    with pytest.raises(AuthorizationDenied):
        policy.authorize(
            principal,
            Purpose(code="CUSTOMER_SERVICE", case_id=None),
            Operation.SEARCH,
        )
