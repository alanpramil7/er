from collections.abc import Mapping
from datetime import UTC, datetime
from hashlib import sha256
from types import MappingProxyType
from uuid import UUID, uuid4

import pytest

from company_resolver.domain.model import DecisionKind
from company_resolver.modules.normalization.model import NormalizedAttribute
from company_resolver.modules.resolution.model import (
    CandidateBlock,
    CandidateCompany,
    CandidateIndex,
    ConstraintStore,
    IdentifierKey,
    ResolutionRunContext,
)
from company_resolver.modules.resolution.service import ResolutionModule


class AttributeStore:
    def __init__(self, attributes: tuple[NormalizedAttribute, ...]) -> None:
        self.attributes = attributes

    def attributes_for(self, source_record_id: UUID) -> tuple[NormalizedAttribute, ...]:
        del source_record_id
        return self.attributes


class Candidates(CandidateIndex):
    def __init__(self, candidates: tuple[CandidateCompany, ...]) -> None:
        self.candidates = candidates
        self.blocks: list[CandidateBlock] = []

    def lookup(self, block: CandidateBlock, *, limit: int) -> tuple[CandidateCompany, ...]:
        self.blocks.append(block)
        return self.candidates[:limit]

    def load(self, company_id: UUID) -> CandidateCompany:
        return next(item for item in self.candidates if item.company_id == company_id)


class Constraints(ConstraintStore):
    def __init__(
        self,
        *,
        pin: UUID | None = None,
        cannot_links: frozenset[UUID] = frozenset(),
        relationship_prohibitions: Mapping[UUID, str] | None = None,
    ) -> None:
        self.pin = pin
        self.cannot_links = cannot_links
        self.relationship_prohibitions = relationship_prohibitions or MappingProxyType({})

    def active_pin(self, source_record_id: UUID) -> UUID | None:
        del source_record_id
        return self.pin

    def source_cannot_links(self, source_record_id: UUID) -> frozenset[UUID]:
        del source_record_id
        return self.cannot_links

    def relationship_prohibition(
        self, source_record_id: UUID, candidate_company_id: UUID
    ) -> str | None:
        del source_record_id
        return self.relationship_prohibitions.get(candidate_company_id)


def attribute(
    source_record_id: UUID,
    attribute_type: str,
    source_field: str,
    value: dict[str, object],
    *,
    verified: bool = False,
) -> NormalizedAttribute:
    return NormalizedAttribute(
        source_record_id=source_record_id,
        attribute_type=attribute_type,
        source_field=source_field,
        raw_value=source_field,
        raw_value_hash=sha256(source_field.encode()).digest(),
        normalized_value=MappingProxyType(value),
        normalization_version="normalization-v1",
        verification_status="verified" if verified else "unverified",
        parsing_status="parsed",
        warnings=(),
        observed_at=datetime(2026, 7, 17, tzinfo=UTC),
    )


def source_attributes(
    source_record_id: UUID,
    *,
    registration_id: str = "01234567",
    name: str = "acme bank plc",
) -> tuple[NormalizedAttribute, ...]:
    return (
        attribute(
            source_record_id,
            "name",
            "legal_name",
            {
                "nfkc": "Acme Bank plc",
                "diacritic_folded": name,
                "token_sorted": "acme bank plc",
                "without_legal_suffix": "acme bank",
                "transliterations": (),
            },
        ),
        attribute(
            source_record_id,
            "identifier",
            "identifiers[0]",
            {
                "identifier_type": "registration_number",
                "authority": "companies_house",
                "jurisdiction_code": "GB",
                "normalized_value": registration_id,
                "format_valid": True,
                "verified": True,
            },
            verified=True,
        ),
    )


def candidate(
    *,
    company_id: UUID | None = None,
    registration_id: str = "01234567",
    name: str = "acme bank plc",
    cluster_size: int = 1,
    include_identifier: bool = True,
) -> CandidateCompany:
    identifiers = (
        (
            IdentifierKey(
                identifier_type="registration_number",
                authority="companies_house",
                jurisdiction_code="GB",
                normalized_value=registration_id,
                verified=True,
                authoritative=True,
            ),
        )
        if include_identifier
        else ()
    )
    return CandidateCompany(
        company_id=company_id or uuid4(),
        entity_version=4,
        preferred_legal_name="Acme Bank plc",
        jurisdiction_code="GB",
        normalized_names=(name,),
        token_sorted_names=("acme bank plc",),
        transliterated_names=(),
        identifiers=identifiers,
        domains=(),
        addresses=(),
        phones=(),
        cluster_size=cluster_size,
    )


def context(*, max_candidates: int = 100) -> ResolutionRunContext:
    return ResolutionRunContext(
        run_id=uuid4(),
        jurisdiction_code="GB",
        residency_partition="UK",
        security_classification="INTERNAL",
        decided_at=datetime(2026, 7, 17, tzinfo=UTC),
        max_candidates=max_candidates,
    )


def resolver(
    source_record_id: UUID,
    attributes: tuple[NormalizedAttribute, ...],
    candidates: tuple[CandidateCompany, ...],
    constraints: Constraints | None = None,
) -> ResolutionModule:
    del source_record_id
    return ResolutionModule.from_config_directory(
        "config/resolution",
        attributes=AttributeStore(attributes),
        candidates=Candidates(candidates),
        constraints=constraints or Constraints(),
    )


def test_candidate_generation_runs_exact_identifier_before_fuzzy_passes() -> None:
    source_record_id = uuid4()
    existing = candidate()
    candidate_index = Candidates((existing,))
    module = ResolutionModule.from_config_directory(
        "config/resolution",
        attributes=AttributeStore(source_attributes(source_record_id)),
        candidates=candidate_index,
        constraints=Constraints(),
    )

    module.resolve(source_record_id, context())

    assert candidate_index.blocks[0].kind.value == "exact_identifier"
    assert any(block.kind.value == "trigram_name_country" for block in candidate_index.blocks)


def test_exact_verified_identifier_assigns_automatically() -> None:
    source_record_id = uuid4()
    existing = candidate()
    result = resolver(source_record_id, source_attributes(source_record_id), (existing,)).resolve(
        source_record_id, context()
    )

    assert result.plan.decision is DecisionKind.ASSIGN
    assert result.plan.candidate_company_id == existing.company_id
    assert result.plan.expected_company_version == 4
    assert result.ranked_candidates[0].exact_identity_anchor is True
    assert any(
        evidence.feature_name == "authoritative_identifier_exact"
        for evidence in result.plan.evidence
    )


def test_fuzzy_name_only_never_assigns_automatically() -> None:
    source_record_id = uuid4()
    attributes = source_attributes(source_record_id, registration_id="99999999")[:1]
    existing = candidate(registration_id="01234567")
    result = resolver(source_record_id, attributes, (existing,)).resolve(
        source_record_id, context()
    )

    assert result.plan.decision is DecisionKind.REVIEW
    assert result.ranked_candidates[0].exact_identity_anchor is False


def test_conflicting_authoritative_identifier_is_hard_reject() -> None:
    source_record_id = uuid4()
    attributes = source_attributes(source_record_id, registration_id="99999999")
    existing = candidate(registration_id="01234567")
    result = resolver(source_record_id, attributes, (existing,)).resolve(
        source_record_id, context()
    )

    assert result.plan.decision is DecisionKind.REJECT
    assert result.plan.reason_code == "CONFLICTING_AUTHORITATIVE_IDENTIFIER"
    assert any(item.kind.value == "contradiction" for item in result.plan.evidence)


def test_cannot_link_prohibits_assignment() -> None:
    source_record_id = uuid4()
    existing = candidate()
    result = resolver(
        source_record_id,
        source_attributes(source_record_id),
        (existing,),
        Constraints(cannot_links=frozenset({existing.company_id})),
    ).resolve(source_record_id, context())

    assert result.plan.decision is DecisionKind.REJECT
    assert result.plan.reason_code == "SOURCE_COMPANY_CANNOT_LINK"


def test_known_parent_or_subsidiary_relationship_prohibits_assignment() -> None:
    source_record_id = uuid4()
    existing = candidate()
    result = resolver(
        source_record_id,
        source_attributes(source_record_id),
        (existing,),
        Constraints(
            relationship_prohibitions=MappingProxyType(
                {existing.company_id: "KNOWN_PARENT_RELATIONSHIP"}
            )
        ),
    ).resolve(source_record_id, context())

    assert result.plan.decision is DecisionKind.REJECT
    assert result.plan.reason_code == "KNOWN_PARENT_RELATIONSHIP"


def test_active_pin_is_an_exact_assignment_anchor() -> None:
    source_record_id = uuid4()
    pinned = candidate(registration_id="00000001")
    result = resolver(
        source_record_id,
        source_attributes(source_record_id, registration_id="99999999"),
        (pinned,),
        Constraints(pin=pinned.company_id),
    ).resolve(source_record_id, context())

    assert result.plan.decision is DecisionKind.ASSIGN
    assert result.plan.candidate_company_id == pinned.company_id
    assert result.plan.reason_code == "ACTIVE_ASSIGNMENT_PIN"


def test_conflicting_pin_and_cannot_link_requires_review() -> None:
    source_record_id = uuid4()
    pinned = candidate()
    result = resolver(
        source_record_id,
        source_attributes(source_record_id),
        (pinned,),
        Constraints(
            pin=pinned.company_id,
            cannot_links=frozenset({pinned.company_id}),
        ),
    ).resolve(source_record_id, context())

    assert result.plan.decision is DecisionKind.REVIEW
    assert result.plan.reason_code == "CONFLICTING_PIN_AND_CANNOT_LINK"


def test_cluster_size_limit_forces_review_even_with_exact_identifier() -> None:
    source_record_id = uuid4()
    oversized = candidate(cluster_size=1000)
    result = resolver(source_record_id, source_attributes(source_record_id), (oversized,)).resolve(
        source_record_id, context()
    )

    assert result.plan.decision is DecisionKind.REVIEW
    assert result.plan.reason_code == "CLUSTER_SIZE_LIMIT"


def test_candidate_cap_breach_forces_review() -> None:
    source_record_id = uuid4()
    candidates = tuple(candidate() for _ in range(3))
    result = resolver(source_record_id, source_attributes(source_record_id), candidates).resolve(
        source_record_id, context(max_candidates=2)
    )

    assert result.candidate_limit_reached is True
    assert result.plan.decision is DecisionKind.REVIEW
    assert result.plan.reason_code == "CANDIDATE_LIMIT_REACHED"


def test_low_probability_candidate_is_rejected() -> None:
    source_record_id = uuid4()
    unrelated = candidate(name="unrelated services llc", include_identifier=False)
    result = resolver(
        source_record_id,
        source_attributes(source_record_id)[:1],
        (unrelated,),
    ).resolve(source_record_id, context())

    assert result.plan.decision is DecisionKind.REJECT
    assert result.plan.reason_code == "LOW_MATCH_PROBABILITY"


def test_similar_but_below_review_threshold_creates_new_entity() -> None:
    source_record_id = uuid4()
    similar = candidate(name="acme bank plx", include_identifier=False)
    result = resolver(
        source_record_id,
        source_attributes(source_record_id)[:1],
        (similar,),
    ).resolve(source_record_id, context())

    assert result.plan.decision is DecisionKind.CREATE


def test_no_candidates_creates_new_legal_entity_profile() -> None:
    source_record_id = uuid4()
    result = resolver(source_record_id, source_attributes(source_record_id), ()).resolve(
        source_record_id, context()
    )

    assert result.plan.decision is DecisionKind.CREATE
    assert result.plan.profile is not None
    assert result.plan.profile.preferred_legal_name == "Acme Bank plc"
    assert result.plan.profile.identifiers[0].normalized_value == "01234567"


def test_invalid_candidate_limit_is_rejected() -> None:
    with pytest.raises(ValueError, match="max candidates"):
        context(max_candidates=0)
