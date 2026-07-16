import math
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast
from uuid import UUID

import yaml
from rapidfuzz.fuzz import ratio

from company_resolver.domain.model import (
    CompanyIdentifier,
    CompanyProfile,
    DecisionKind,
    EvidenceKind,
    IdentifierVerification,
    IdentityEvidence,
    ResolutionPlan,
)
from company_resolver.modules.normalization.model import NormalizedAttribute
from company_resolver.modules.resolution.model import (
    BlockKind,
    CandidateBlock,
    CandidateCompany,
    CandidateIndex,
    ConstraintStore,
    IdentifierKey,
    NormalizedAttributeReader,
    RankedCandidate,
    ResolutionConfiguration,
    ResolutionOutcome,
    ResolutionRunContext,
    ReviewStore,
)


class ResolutionModule:
    def __init__(
        self,
        *,
        configuration: ResolutionConfiguration,
        attributes: NormalizedAttributeReader,
        candidates: CandidateIndex,
        constraints: ConstraintStore,
        reviews: ReviewStore | None = None,
    ) -> None:
        self._configuration = configuration
        self._attributes = attributes
        self._candidates = candidates
        self._constraints = constraints
        self._reviews = reviews

    @classmethod
    def from_config_directory(
        cls,
        directory: str | Path,
        *,
        attributes: NormalizedAttributeReader,
        candidates: CandidateIndex,
        constraints: ConstraintStore,
        reviews: ReviewStore | None = None,
    ) -> "ResolutionModule":
        root = Path(directory)
        blocking = cls._load_yaml(root / "blocking-v1.yaml")
        features = cls._load_yaml(root / "features-v1.yaml")
        ruleset = cls._load_yaml(root / "ruleset-v1.yaml")
        thresholds = cls._load_yaml(root / "thresholds-v1.yaml")
        raw_weights = cast(Mapping[str, object], features["weights"])
        configuration = ResolutionConfiguration(
            ruleset_version=str(ruleset["version"]),
            model_version=str(ruleset["model_version"]),
            threshold_version=str(thresholds["version"]),
            normalization_version=str(ruleset["normalization_version"]),
            blocking_version=str(blocking["version"]),
            feature_version=str(features["version"]),
            block_order=tuple(
                BlockKind(str(item)) for item in cast(list[object], blocking["passes"])
            ),
            per_block_limit=int(str(blocking["per_block_limit"])),
            default_max_candidates=int(str(blocking["max_candidates"])),
            max_cluster_size=int(str(ruleset["max_cluster_size"])),
            prior_log_odds=float(str(features["prior_log_odds"])),
            weights=MappingProxyType(
                {name: float(str(value)) for name, value in raw_weights.items()}
            ),
            auto_assign_probability=float(str(thresholds["auto_assign_probability"])),
            review_probability=float(str(thresholds["review_probability"])),
            reject_probability=float(str(thresholds["reject_probability"])),
            new_entity_max_probability=float(str(thresholds["new_entity_max_probability"])),
        )
        return cls(
            configuration=configuration,
            attributes=attributes,
            candidates=candidates,
            constraints=constraints,
            reviews=reviews,
        )

    def resolve(self, source_record_id: UUID, context: ResolutionRunContext) -> ResolutionOutcome:
        attributes = self._attributes.attributes_for(source_record_id)
        pin = self._constraints.active_pin(source_record_id)
        cannot_links = self._constraints.source_cannot_links(source_record_id)
        if pin is not None:
            pinned = self._candidates.load(pin)
            if pin in cannot_links:
                evidence = (
                    self._evidence(
                        EvidenceKind.CONTRADICTION,
                        "pin_cannot_link_conflict",
                        "explicit_conflict",
                        "Active pin and cannot-link constraints conflict",
                        self._weight("cannot_link"),
                        0.0,
                    ),
                )
                plan = self._plan(
                    source_record_id,
                    DecisionKind.REVIEW,
                    pinned,
                    evidence,
                    "CONFLICTING_PIN_AND_CANNOT_LINK",
                    context,
                )
                outcome = ResolutionOutcome(
                    plan,
                    (
                        RankedCandidate(
                            company=pinned,
                            probability=0.0,
                            total_weight=self._weight("cannot_link"),
                            exact_identity_anchor=False,
                            evidence=evidence,
                            block_kinds=(),
                            prohibited_reason="CONFLICTING_PIN_AND_CANNOT_LINK",
                        ),
                    ),
                    False,
                )
                if self._reviews is not None:
                    self._reviews.persist(outcome, context)
                return outcome
            evidence = (
                IdentityEvidence(
                    kind=EvidenceKind.AUTHORITATIVE_CROSSWALK,
                    feature_name="active_assignment_pin",
                    comparison="exact",
                    explanation="An active steward pin requires this assignment",
                    ruleset_version=self._configuration.ruleset_version,
                    match_weight=self._weight("pin_match"),
                ),
            )
            plan = self._plan(
                source_record_id,
                DecisionKind.ASSIGN,
                pinned,
                evidence,
                "ACTIVE_ASSIGNMENT_PIN",
                context,
            )
            ranked = RankedCandidate(
                company=pinned,
                probability=1.0,
                total_weight=self._weight("pin_match"),
                exact_identity_anchor=True,
                evidence=evidence,
                block_kinds=(),
            )
            return ResolutionOutcome(plan, (ranked,), False)

        blocks = self._blocks(attributes, context)
        maximum = min(context.max_candidates, self._configuration.default_max_candidates)
        candidate_map: dict[UUID, CandidateCompany] = {}
        block_kinds: dict[UUID, set[BlockKind]] = {}
        limit_reached = False
        for block in blocks:
            found = self._candidates.lookup(block, limit=self._configuration.per_block_limit)
            for candidate in found:
                if candidate.company_id not in candidate_map and len(candidate_map) >= maximum:
                    limit_reached = True
                    break
                candidate_map[candidate.company_id] = candidate
                block_kinds.setdefault(candidate.company_id, set()).add(block.kind)
            if len(found) >= self._configuration.per_block_limit:
                limit_reached = True
            if len(candidate_map) >= maximum:
                if len(found) > 0:
                    limit_reached = True
                break

        if not candidate_map:
            outcome = ResolutionOutcome(
                plan=self._create_plan(source_record_id, attributes, context),
                ranked_candidates=(),
                candidate_limit_reached=False,
            )
            return outcome

        ranked = tuple(
            sorted(
                (
                    self._score(
                        attributes,
                        candidate,
                        tuple(sorted(block_kinds[candidate.company_id], key=str)),
                        context,
                        candidate.company_id in cannot_links,
                        self._constraints.relationship_prohibition(
                            source_record_id, candidate.company_id
                        ),
                    )
                    for candidate in candidate_map.values()
                ),
                key=lambda item: (-item.probability, str(item.company.company_id)),
            )
        )
        best = ranked[0]
        if limit_reached:
            plan = self._plan(
                source_record_id,
                DecisionKind.REVIEW,
                best.company,
                best.evidence,
                "CANDIDATE_LIMIT_REACHED",
                context,
            )
        elif best.prohibited_reason is not None:
            decision = (
                DecisionKind.REVIEW
                if best.prohibited_reason == "CLUSTER_SIZE_LIMIT"
                else DecisionKind.REJECT
            )
            plan = self._plan(
                source_record_id,
                decision,
                best.company,
                best.evidence,
                best.prohibited_reason,
                context,
            )
        elif (
            best.exact_identity_anchor
            and best.probability >= self._configuration.auto_assign_probability
        ):
            plan = self._plan(
                source_record_id,
                DecisionKind.ASSIGN,
                best.company,
                best.evidence,
                "EXACT_IDENTITY_AUTO_ASSIGN",
                context,
            )
        elif best.probability >= self._configuration.review_probability:
            plan = self._plan(
                source_record_id,
                DecisionKind.REVIEW,
                best.company,
                best.evidence,
                "AMBIGUOUS_IDENTITY_REVIEW",
                context,
            )
        elif best.probability <= self._configuration.reject_probability:
            plan = self._plan(
                source_record_id,
                DecisionKind.REJECT,
                best.company,
                best.evidence,
                "LOW_MATCH_PROBABILITY",
                context,
            )
        elif best.probability <= self._configuration.new_entity_max_probability:
            plan = self._create_plan(source_record_id, attributes, context)
        else:
            plan = self._plan(
                source_record_id,
                DecisionKind.REVIEW,
                best.company,
                best.evidence,
                "AMBIGUOUS_IDENTITY_REVIEW",
                context,
            )
        outcome = ResolutionOutcome(plan, ranked, limit_reached)
        if plan.decision is DecisionKind.REVIEW and self._reviews is not None:
            self._reviews.persist(outcome, context)
        return outcome

    def _score(
        self,
        attributes: tuple[NormalizedAttribute, ...],
        candidate: CandidateCompany,
        block_kinds: tuple[BlockKind, ...],
        context: ResolutionRunContext,
        cannot_link: bool,
        relationship_prohibition: str | None,
    ) -> RankedCandidate:
        source_identifiers = self._identifiers(attributes)
        source_names = self._values(attributes, "name", "diacritic_folded")
        source_domains = self._values(attributes, "domain", "registrable_domain")
        source_addresses = self._values(attributes, "address", "normalized_address")
        source_phones = self._values(attributes, "phone", "e164")
        evidence: list[IdentityEvidence] = []
        total = self._configuration.prior_log_odds
        exact_anchor = False
        prohibited_reason: str | None = None

        source_by_authority = self._identifier_sets(source_identifiers)
        candidate_by_authority = self._identifier_sets(candidate.identifiers)
        for authority_key, source_values in source_by_authority.items():
            candidate_values = candidate_by_authority.get(authority_key, set())
            if not candidate_values:
                continue
            overlap = source_values & candidate_values
            if overlap:
                weight = self._weight("authoritative_identifier_exact")
                total += weight
                exact_anchor = True
                evidence.append(
                    self._evidence(
                        EvidenceKind.AUTHORITATIVE_IDENTIFIER,
                        "authoritative_identifier_exact",
                        "exact",
                        "Verified authoritative identifier agrees",
                        weight,
                        1.0,
                    )
                )
            else:
                weight = self._weight("authoritative_identifier_conflict")
                total += weight
                prohibited_reason = "CONFLICTING_AUTHORITATIVE_IDENTIFIER"
                evidence.append(
                    self._evidence(
                        EvidenceKind.CONTRADICTION,
                        "authoritative_identifier_conflict",
                        "different",
                        "Verified identifiers from the same authority conflict",
                        weight,
                        0.0,
                    )
                )

        name_similarity = max(
            (
                ratio(source_name, candidate_name) / 100.0
                for source_name in source_names
                for candidate_name in candidate.normalized_names
            ),
            default=0.0,
        )
        if name_similarity == 1.0:
            weight = self._weight("name_exact")
            total += weight
            evidence.append(
                self._evidence(
                    EvidenceKind.FUZZY_NAME,
                    "name_exact",
                    "exact_normalized",
                    "Normalized legal or alias name agrees",
                    weight,
                    name_similarity,
                )
            )
        elif name_similarity >= 0.90:
            weight = self._weight("name_high_similarity")
            total += weight
            evidence.append(
                self._evidence(
                    EvidenceKind.FUZZY_NAME,
                    "name_high_similarity",
                    "trigram_or_edit",
                    "Names have high lexical similarity",
                    weight,
                    name_similarity,
                )
            )
        elif name_similarity >= 0.70:
            weight = self._weight("name_medium_similarity")
            total += weight
            evidence.append(
                self._evidence(
                    EvidenceKind.FUZZY_NAME,
                    "name_medium_similarity",
                    "trigram_or_edit",
                    "Names have medium lexical similarity",
                    weight,
                    name_similarity,
                )
            )

        total += self._exact_feature(
            evidence,
            source_domains,
            candidate.domains,
            "verified_domain_exact",
            EvidenceKind.DOMAIN,
            "Verified registrable domain agrees",
        )
        total += self._exact_feature(
            evidence,
            source_addresses,
            candidate.addresses,
            "address_exact",
            EvidenceKind.ADDRESS,
            "Normalized address agrees",
        )
        total += self._exact_feature(
            evidence,
            source_phones,
            candidate.phones,
            "phone_exact",
            EvidenceKind.PHONE,
            "Normalized phone agrees",
        )
        if context.jurisdiction_code and candidate.jurisdiction_code:
            feature = (
                "jurisdiction_agreement"
                if context.jurisdiction_code == candidate.jurisdiction_code
                else "jurisdiction_conflict"
            )
            weight = self._weight(feature)
            total += weight
            evidence.append(
                self._evidence(
                    EvidenceKind.CONTRADICTION if weight < 0 else EvidenceKind.FUZZY_NAME,
                    feature,
                    "exact" if weight > 0 else "different",
                    "Jurisdiction comparison",
                    weight,
                    1.0 if weight > 0 else 0.0,
                )
            )
        if cannot_link:
            weight = self._weight("cannot_link")
            total += weight
            prohibited_reason = "SOURCE_COMPANY_CANNOT_LINK"
            evidence.append(
                self._evidence(
                    EvidenceKind.CONTRADICTION,
                    "cannot_link",
                    "explicit",
                    "An active source-to-company cannot-link prohibits assignment",
                    weight,
                    0.0,
                )
            )
        if relationship_prohibition is not None:
            weight = self._weight("relationship_prohibition")
            total += weight
            prohibited_reason = relationship_prohibition
            evidence.append(
                self._evidence(
                    EvidenceKind.CONTRADICTION,
                    "relationship_prohibition",
                    "known_relationship",
                    "A known non-identity company relationship prohibits assignment",
                    weight,
                    0.0,
                )
            )
        if candidate.cluster_size >= self._configuration.max_cluster_size:
            weight = self._weight("cluster_size_limit")
            total += weight
            prohibited_reason = prohibited_reason or "CLUSTER_SIZE_LIMIT"
            evidence.append(
                self._evidence(
                    EvidenceKind.CONTRADICTION,
                    "cluster_size_limit",
                    "limit_reached",
                    "Candidate cluster reached the governed size limit",
                    weight,
                    float(candidate.cluster_size),
                )
            )
        probability = 1.0 / (1.0 + math.exp(-max(-100.0, min(100.0, total))))
        return RankedCandidate(
            company=candidate,
            probability=probability,
            total_weight=total,
            exact_identity_anchor=exact_anchor,
            evidence=tuple(evidence),
            block_kinds=block_kinds,
            prohibited_reason=prohibited_reason,
        )

    def _blocks(
        self,
        attributes: tuple[NormalizedAttribute, ...],
        context: ResolutionRunContext,
    ) -> tuple[CandidateBlock, ...]:
        blocks: list[CandidateBlock] = []
        for identifier in self._identifiers(attributes):
            if identifier.verified:
                blocks.append(
                    CandidateBlock(
                        BlockKind.EXACT_IDENTIFIER,
                        (
                            identifier.identifier_type,
                            identifier.authority or "",
                            identifier.jurisdiction_code or "",
                            identifier.normalized_value,
                        ),
                    )
                )
        for domain in self._values(attributes, "domain", "registrable_domain"):
            blocks.append(CandidateBlock(BlockKind.EXACT_DOMAIN, (domain,)))
        names = self._values(attributes, "name", "diacritic_folded")
        token_names = self._values(attributes, "name", "token_sorted")
        for name in names:
            if name:
                blocks.append(
                    CandidateBlock(
                        BlockKind.NAME_PREFIX_COUNTRY,
                        (name[: min(6, len(name))], context.jurisdiction_code or ""),
                    )
                )
                blocks.append(
                    CandidateBlock(
                        BlockKind.TRIGRAM_NAME_COUNTRY,
                        (name, context.jurisdiction_code or ""),
                    )
                )
        for token_name in token_names:
            blocks.append(
                CandidateBlock(
                    BlockKind.TOKEN_SORTED_JURISDICTION,
                    (token_name, context.jurisdiction_code or ""),
                )
            )
        for transliteration in self._transliterations(attributes):
            blocks.append(
                CandidateBlock(
                    BlockKind.TRANSLITERATION_COUNTRY,
                    (transliteration, context.jurisdiction_code or ""),
                )
            )
        for components in self._address_components(attributes):
            postal_code = components.get("postal_code")
            city = components.get("city")
            for name in names:
                if postal_code:
                    blocks.append(
                        CandidateBlock(
                            BlockKind.NAME_POSTAL_PREFIX,
                            (name, postal_code[:4], context.jurisdiction_code or ""),
                        )
                    )
                if city:
                    blocks.append(
                        CandidateBlock(
                            BlockKind.NAME_CITY,
                            (name, city, context.jurisdiction_code or ""),
                        )
                    )
        unique_blocks = tuple(dict.fromkeys(blocks))
        order = {
            block_kind: index for index, block_kind in enumerate(self._configuration.block_order)
        }
        return tuple(
            sorted(
                unique_blocks,
                key=lambda block: (order.get(block.kind, len(order)), block.values),
            )
        )

    def _create_plan(
        self,
        source_record_id: UUID,
        attributes: tuple[NormalizedAttribute, ...],
        context: ResolutionRunContext,
    ) -> ResolutionPlan:
        names = self._values(attributes, "name", "nfkc")
        identifiers = tuple(
            CompanyIdentifier(
                identifier_type=item.identifier_type,
                authority=item.authority,
                jurisdiction_code=item.jurisdiction_code,
                raw_value=item.normalized_value,
                normalized_value=item.normalized_value,
                verification_status=IdentifierVerification.VERIFIED
                if item.verified
                else IdentifierVerification.UNVERIFIED,
                is_authoritative=item.authoritative,
            )
            for item in self._identifiers(attributes)
        )
        profile = CompanyProfile(
            preferred_legal_name=names[0] if names else f"Unresolved {source_record_id}",
            jurisdiction_code=context.jurisdiction_code,
            legal_form_code=None,
            lifecycle_status="active",
            survivorship_ruleset_version="survivorship-v1",
            residency_partition=context.residency_partition,
            security_classification=context.security_classification,
            identifiers=identifiers,
        )
        return ResolutionPlan(
            source_record_id=source_record_id,
            decision=DecisionKind.CREATE,
            candidate_company_id=None,
            expected_company_version=None,
            profile=profile,
            evidence=(),
            reason_code="NO_VIABLE_EXISTING_ENTITY",
            ruleset_version=self._configuration.ruleset_version,
            normalization_version=self._configuration.normalization_version,
            decided_at=context.decided_at,
        )

    def _plan(
        self,
        source_record_id: UUID,
        decision: DecisionKind,
        candidate: CandidateCompany,
        evidence: tuple[IdentityEvidence, ...],
        reason_code: str,
        context: ResolutionRunContext,
    ) -> ResolutionPlan:
        return ResolutionPlan(
            source_record_id=source_record_id,
            decision=decision,
            candidate_company_id=candidate.company_id,
            expected_company_version=candidate.entity_version
            if decision is DecisionKind.ASSIGN
            else None,
            profile=None,
            evidence=evidence,
            reason_code=reason_code,
            ruleset_version=self._configuration.ruleset_version,
            normalization_version=self._configuration.normalization_version,
            decided_at=context.decided_at,
        )

    def _exact_feature(
        self,
        evidence: list[IdentityEvidence],
        source_values: tuple[str, ...],
        candidate_values: tuple[str, ...],
        feature_name: str,
        kind: EvidenceKind,
        explanation: str,
    ) -> float:
        if not set(source_values) & set(candidate_values):
            return 0.0
        weight = self._weight(feature_name)
        evidence.append(
            self._evidence(
                kind,
                feature_name,
                "exact",
                explanation,
                weight,
                1.0,
            )
        )
        return weight

    def _evidence(
        self,
        kind: EvidenceKind,
        feature_name: str,
        comparison: str,
        explanation: str,
        weight: float,
        value: float,
    ) -> IdentityEvidence:
        return IdentityEvidence(
            kind=kind,
            feature_name=feature_name,
            comparison=comparison,
            explanation=explanation,
            ruleset_version=self._configuration.ruleset_version,
            feature_value=value,
            match_weight=weight,
        )

    def _weight(self, feature_name: str) -> float:
        return self._configuration.weights.get(feature_name, 0.0)

    @staticmethod
    def _mapping(attribute: NormalizedAttribute) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], attribute.normalized_value)

    @classmethod
    def _values(
        cls,
        attributes: tuple[NormalizedAttribute, ...],
        attribute_type: str,
        key: str,
    ) -> tuple[str, ...]:
        return tuple(
            str(value)
            for attribute in attributes
            if attribute.attribute_type == attribute_type
            if (value := cls._mapping(attribute).get(key)) not in (None, "")
        )

    @classmethod
    def _identifiers(cls, attributes: tuple[NormalizedAttribute, ...]) -> tuple[IdentifierKey, ...]:
        identifiers: list[IdentifierKey] = []
        for attribute in attributes:
            if attribute.attribute_type != "identifier":
                continue
            value = cls._mapping(attribute)
            normalized_value = str(value.get("normalized_value", ""))
            if not normalized_value:
                continue
            verified = bool(value.get("verified", False)) and bool(value.get("format_valid", False))
            identifier_type = str(value.get("identifier_type", "unknown"))
            identifiers.append(
                IdentifierKey(
                    identifier_type=identifier_type,
                    authority=cls._optional(value.get("authority")),
                    jurisdiction_code=cls._optional(value.get("jurisdiction_code")),
                    normalized_value=normalized_value,
                    verified=verified,
                    authoritative=verified
                    and identifier_type in {"registration_number", "lei", "bank_golden_key"},
                )
            )
        return tuple(identifiers)

    @classmethod
    def _transliterations(cls, attributes: tuple[NormalizedAttribute, ...]) -> tuple[str, ...]:
        values: list[str] = []
        for attribute in attributes:
            if attribute.attribute_type != "name":
                continue
            raw_items = cls._mapping(attribute).get("transliterations", ())
            if not isinstance(raw_items, tuple):
                continue
            for raw_item in cast(tuple[object, ...], raw_items):
                if isinstance(raw_item, Mapping):
                    item = cast(Mapping[str, object], raw_item)
                    value = item.get("value")
                    if value:
                        values.append(str(value))
        return tuple(values)

    @classmethod
    def _address_components(
        cls, attributes: tuple[NormalizedAttribute, ...]
    ) -> tuple[Mapping[str, str], ...]:
        results: list[Mapping[str, str]] = []
        for attribute in attributes:
            if attribute.attribute_type != "address":
                continue
            raw_components = cls._mapping(attribute).get("components")
            if not isinstance(raw_components, Mapping):
                continue
            components = cast(Mapping[str, object], raw_components)
            results.append(
                MappingProxyType(
                    {
                        str(key): str(value).casefold()
                        for key, value in components.items()
                        if value not in (None, "")
                    }
                )
            )
        return tuple(results)

    @staticmethod
    def _identifier_sets(
        identifiers: tuple[IdentifierKey, ...],
    ) -> dict[tuple[str, str | None, str | None], set[str]]:
        result: dict[tuple[str, str | None, str | None], set[str]] = {}
        for identifier in identifiers:
            if identifier.verified and identifier.authoritative:
                result.setdefault(identifier.authority_key, set()).add(identifier.normalized_value)
        return result

    @staticmethod
    def _optional(value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _load_yaml(path: Path) -> dict[str, object]:
        loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"resolution config {path} must contain a mapping")
        return cast(dict[str, object], loaded)
