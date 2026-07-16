from datetime import UTC, datetime
from uuid import uuid4

import pytest

from company_resolver.domain.errors import DomainValidationError
from company_resolver.domain.model import (
    CompanyProfile,
    DecisionKind,
    EvidenceKind,
    IdentityEvidence,
    ResolutionPlan,
)


def exact_identifier_evidence() -> IdentityEvidence:
    return IdentityEvidence(
        kind=EvidenceKind.AUTHORITATIVE_IDENTIFIER,
        feature_name="registration_identifier",
        comparison="exact",
        explanation="Verified registration identifier agrees",
        ruleset_version="rules-v1",
    )


def fuzzy_name_evidence() -> IdentityEvidence:
    return IdentityEvidence(
        kind=EvidenceKind.FUZZY_NAME,
        feature_name="legal_name_similarity",
        comparison="jaro_winkler",
        explanation="Names are lexically similar",
        ruleset_version="rules-v1",
        feature_value=0.98,
    )


def test_assign_plan_requires_exact_identity_anchor() -> None:
    with pytest.raises(DomainValidationError, match="exact identity evidence"):
        ResolutionPlan(
            source_record_id=uuid4(),
            decision=DecisionKind.ASSIGN,
            candidate_company_id=uuid4(),
            expected_company_version=3,
            profile=None,
            evidence=(fuzzy_name_evidence(),),
            reason_code="FUZZY_NAME_ONLY",
            ruleset_version="rules-v1",
            normalization_version="normalization-v1",
            decided_at=datetime.now(UTC),
        )


def test_assign_plan_requires_candidate_and_expected_version() -> None:
    with pytest.raises(DomainValidationError, match="candidate company"):
        ResolutionPlan(
            source_record_id=uuid4(),
            decision=DecisionKind.ASSIGN,
            candidate_company_id=None,
            expected_company_version=None,
            profile=None,
            evidence=(exact_identifier_evidence(),),
            reason_code="EXACT_REGISTRATION_ID",
            ruleset_version="rules-v1",
            normalization_version="normalization-v1",
            decided_at=datetime.now(UTC),
        )


def test_create_company_plan_requires_profile_and_no_candidate() -> None:
    profile = CompanyProfile(
        preferred_legal_name="Acme Bank plc",
        jurisdiction_code="GB",
        legal_form_code="PLC",
        lifecycle_status="active",
        survivorship_ruleset_version="survivorship-v1",
        residency_partition="UK",
        security_classification="INTERNAL",
    )

    plan = ResolutionPlan(
        source_record_id=uuid4(),
        decision=DecisionKind.CREATE,
        candidate_company_id=None,
        expected_company_version=None,
        profile=profile,
        evidence=(),
        reason_code="NO_EXISTING_ENTITY",
        ruleset_version="rules-v1",
        normalization_version="normalization-v1",
        decided_at=datetime.now(UTC),
    )

    assert plan.profile == profile
    assert plan.decision is DecisionKind.CREATE


def test_domain_values_are_immutable() -> None:
    evidence = exact_identifier_evidence()

    with pytest.raises((AttributeError, TypeError)):
        evidence.feature_name = "changed"  # type: ignore[misc]
