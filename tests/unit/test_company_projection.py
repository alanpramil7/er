from dataclasses import replace
from datetime import UTC, date, datetime
from uuid import UUID

from company_resolver.domain.model import IdentifierVerification
from company_resolver.modules.projection import (
    CompanyAddress,
    CompanyDomain,
    CompanyIdentifier,
    CompanyName,
    CompanyProjectionSourceData,
    CompanyProjector,
    IdentityConfidenceSummary,
    ProjectionDisposition,
    ProjectionState,
    ProjectionStateUpdate,
    RelationshipCount,
    build_company_projection,
)

COMPANY_ID = UUID("018fa7b9-21f4-7c55-8d3a-4f58b4a10331")
INDEXED_AT = datetime(2026, 7, 16, 10, 15, 32, tzinfo=UTC)
UPDATED_AT = datetime(2026, 7, 16, 10, 15, 30, tzinfo=UTC)


def source_data(*, reverse: bool = False) -> CompanyProjectionSourceData:
    names = (
        CompanyName(
            name_type="trading",
            value="Acme Banking",
            normalized="acme banking",
            compact="acmebanking",
            token_sorted="acme banking",
            language_code="en",
            script_code="Latn",
            transliteration_method=None,
            is_preferred=False,
        ),
        CompanyName(
            name_type="transliterated",
            value="Akme Bank",
            normalized="akme bank",
            compact="akmebank",
            token_sorted="akme bank",
            language_code="ru-Latn",
            script_code="Latn",
            transliteration_method="ISO-9",
            is_preferred=False,
        ),
        CompanyName(
            name_type="legal",
            value="АКМЕ Банк",
            normalized="акме банк",
            compact="акмебанк",
            token_sorted="банк акме",
            language_code="ru",
            script_code="Cyrl",
            transliteration_method=None,
            is_preferred=False,
        ),
        CompanyName(
            name_type="legal",
            value="ACME Bank plc",
            normalized="acme bank",
            compact="acmebank",
            token_sorted="acme bank",
            language_code="en",
            script_code="Latn",
            transliteration_method=None,
            is_preferred=True,
        ),
    )
    identifiers = (
        CompanyIdentifier(
            identifier_type="lei",
            authority="GLEIF",
            jurisdiction_code=None,
            value="5493001KJTIIGC8Y1R12",
            check_status="valid",
            verification_status=IdentifierVerification.VERIFIED,
            is_authoritative=True,
        ),
        CompanyIdentifier(
            identifier_type="company_number",
            authority="companies_house",
            jurisdiction_code="GB",
            value="01234567",
            check_status="valid",
            verification_status=IdentifierVerification.VERIFIED,
            is_authoritative=True,
        ),
    )
    domains = (
        CompanyDomain(
            value="www.acmebank.example",
            registrable_domain="acmebank.example",
            verification_status="verified",
            is_group_domain=False,
            is_service_provider=False,
        ),
        CompanyDomain(
            value="group.acme.example",
            registrable_domain="acme.example",
            verification_status="unverified",
            is_group_domain=True,
            is_service_provider=False,
        ),
    )
    addresses = (
        CompanyAddress(
            address_type="registered",
            normalized="1 example street london ec2a 1aa",
            components={"street": "1 Example Street"},
            country_code="GB",
            city="London",
            postal_code="EC2A 1AA",
            verification_status="verified",
        ),
        CompanyAddress(
            address_type="branch",
            normalized="2 high street edinburgh eh1 1aa",
            components={"street": "2 High Street"},
            country_code="GB",
            city="Edinburgh",
            postal_code="EH1 1AA",
            verification_status="unverified",
        ),
    )
    relationships = (
        RelationshipCount(
            scope="company",
            direction="outbound",
            relationship_type="subsidiary",
            record_type=None,
            count=7,
        ),
        RelationshipCount(
            scope="related_record",
            direction=None,
            relationship_type="subject",
            record_type="document",
            count=84,
        ),
    )
    if reverse:
        names = tuple(reversed(names))
        identifiers = tuple(reversed(identifiers))
        domains = tuple(reversed(domains))
        addresses = tuple(reversed(addresses))
        relationships = tuple(reversed(relationships))
    return CompanyProjectionSourceData(
        company_id=COMPANY_ID,
        entity_version=184,
        preferred_name="ACME Bank plc",
        jurisdiction_code="GB",
        legal_form_code="PLC",
        lifecycle_status="active",
        incorporated_on=date(1988, 4, 12),
        dissolved_on=None,
        retired_at=None,
        merged_into_company_id=None,
        residency_partition="UK",
        security_classification="INTERNAL",
        updated_at=UPDATED_AT,
        names=names,
        identifiers=identifiers,
        domains=domains,
        addresses=addresses,
        relationship_counts=relationships,
        identity_confidence=IdentityConfidenceSummary(
            assignment_count=3,
            confidence_bands=(("exact", 2), ("new", 1)),
            probability_min=None,
            probability_max=None,
            probability_average=None,
        ),
    )


class RecordingSource:
    def __init__(self, data: CompanyProjectionSourceData) -> None:
        self.data = data
        self.loaded: list[UUID] = []

    def load(self, company_id: UUID) -> CompanyProjectionSourceData:
        self.loaded.append(company_id)
        return self.data


class RecordingStateStore:
    def __init__(self, current: ProjectionState | None) -> None:
        self.current = current
        self.advanced: list[ProjectionState] = []

    def load(self, projection_name: str, company_id: UUID) -> ProjectionState | None:
        assert projection_name == "company-search"
        assert company_id == COMPANY_ID
        return self.current

    def advance(self, candidate: ProjectionState) -> ProjectionStateUpdate:
        self.advanced.append(candidate)
        return ProjectionStateUpdate(
            disposition=ProjectionDisposition.APPLY,
            state=candidate,
        )


def test_projection_document_is_compact_complete_and_deterministic() -> None:
    first = build_company_projection(
        source_data(), projection_version="company-search-v7", indexed_at=INDEXED_AT
    )
    reordered = build_company_projection(
        source_data(reverse=True),
        projection_version="company-search-v7",
        indexed_at=INDEXED_AT,
    )

    reindexed = build_company_projection(
        source_data(),
        projection_version="company-search-v7",
        indexed_at=datetime(2026, 7, 17, 12, tzinfo=UTC),
    )

    assert first == reordered
    assert first.content_hash == reindexed.content_hash
    assert first.document["indexed_at"] != reindexed.document["indexed_at"]
    assert first.content_hash.hex() == (
        "2928c9a0133f501220087a0fbf623329341828feeaeb18c4531326d492dbcf75"
    )
    assert first.document == {
        "company_id": str(COMPANY_ID),
        "entity_version": 184,
        "projection_version": "company-search-v7",
        "preferred_name": "ACME Bank plc",
        "preferred_name_normalized": "acme bank",
        "names": [
            {
                "type": "legal",
                "value": "ACME Bank plc",
                "normalized": "acme bank",
                "compact": "acmebank",
                "token_sorted": "acme bank",
                "language": "en",
                "script": "Latn",
                "transliteration_method": None,
                "preferred": True,
            },
            {
                "type": "legal",
                "value": "АКМЕ Банк",
                "normalized": "акме банк",
                "compact": "акмебанк",
                "token_sorted": "банк акме",
                "language": "ru",
                "script": "Cyrl",
                "transliteration_method": None,
                "preferred": False,
            },
            {
                "type": "trading",
                "value": "Acme Banking",
                "normalized": "acme banking",
                "compact": "acmebanking",
                "token_sorted": "acme banking",
                "language": "en",
                "script": "Latn",
                "transliteration_method": None,
                "preferred": False,
            },
            {
                "type": "transliterated",
                "value": "Akme Bank",
                "normalized": "akme bank",
                "compact": "akmebank",
                "token_sorted": "akme bank",
                "language": "ru-Latn",
                "script": "Latn",
                "transliteration_method": "ISO-9",
                "preferred": False,
            },
        ],
        "aliases_flat": ["acme banking", "akme bank", "акме банк"],
        "native_names": ["АКМЕ Банк"],
        "transliterated_names": ["Akme Bank"],
        "exact_keywords": [
            "01234567",
            "018fa7b9-21f4-7c55-8d3a-4f58b4a10331",
            "5493001kjtiigc8y1r12",
            "acme bank",
            "acme banking",
            "acme.example",
            "acmebank",
            "acmebank.example",
            "acmebanking",
            "active",
            "akme bank",
            "akmebank",
            "ec2a 1aa",
            "eh1 1aa",
            "gb",
            "group.acme.example",
            "internal",
            "plc",
            "uk",
            "www.acmebank.example",
            "акме банк",
            "акмебанк",
        ],
        "source_systems": [],
        "lei_values": ["5493001KJTIIGC8Y1R12"],
        "registration_values": ["01234567"],
        "domain_values": ["group.acme.example", "www.acmebank.example"],
        "identifiers": [
            {
                "type": "company_number",
                "authority": "companies_house",
                "jurisdiction": "GB",
                "value": "01234567",
                "check_status": "valid",
                "verification_status": "verified",
                "authoritative": True,
            },
            {
                "type": "lei",
                "authority": "GLEIF",
                "jurisdiction": None,
                "value": "5493001KJTIIGC8Y1R12",
                "check_status": "valid",
                "verification_status": "verified",
                "authoritative": True,
            },
        ],
        "domains": [
            {
                "value": "group.acme.example",
                "registrable_domain": "acme.example",
                "verification_status": "unverified",
                "group_domain": True,
                "service_provider": False,
            },
            {
                "value": "www.acmebank.example",
                "registrable_domain": "acmebank.example",
                "verification_status": "verified",
                "group_domain": False,
                "service_provider": False,
            },
        ],
        "addresses": [
            {
                "type": "branch",
                "normalized": "2 high street edinburgh eh1 1aa",
                "components": {"street": "2 High Street"},
                "country": "GB",
                "city": "Edinburgh",
                "postal_code": "EH1 1AA",
                "verification_status": "unverified",
            },
            {
                "type": "registered",
                "normalized": "1 example street london ec2a 1aa",
                "components": {"street": "1 Example Street"},
                "country": "GB",
                "city": "London",
                "postal_code": "EC2A 1AA",
                "verification_status": "verified",
            },
        ],
        "countries": ["GB"],
        "cities": ["edinburgh", "london"],
        "postal_codes": ["ec2a 1aa", "eh1 1aa"],
        "address_search": [
            "1 example street london ec2a 1aa",
            "2 high street edinburgh eh1 1aa",
        ],
        "jurisdiction_code": "GB",
        "legal_form": "PLC",
        "status": "active",
        "incorporated_on": "1988-04-12",
        "dissolved_on": None,
        "retired": False,
        "merged_into_company_id": None,
        "security_tags": ["INTERNAL"],
        "residency_partition": "UK",
        "relationship_counts": [
            {
                "scope": "company",
                "direction": "outbound",
                "type": "subsidiary",
                "record_type": None,
                "count": 7,
            },
            {
                "scope": "related_record",
                "direction": None,
                "type": "subject",
                "record_type": "document",
                "count": 84,
            },
        ],
        "identity_confidence": {
            "assignment_count": 3,
            "bands": {"exact": 2, "new": 1},
            "probability_min": None,
            "probability_max": None,
            "probability_average": None,
        },
        "updated_at": "2026-07-16T10:15:30Z",
        "indexed_at": "2026-07-16T10:15:32Z",
        "content_hash": "2928c9a0133f501220087a0fbf623329341828feeaeb18c4531326d492dbcf75",
    }


def test_application_never_regresses_and_distinguishes_duplicate_from_repair() -> None:
    candidate = build_company_projection(
        source_data(), projection_version="company-search-v7", indexed_at=INDEXED_AT
    )
    current = ProjectionState(
        projection_name="company-search",
        company_id=COMPANY_ID,
        entity_version=184,
        projection_version="company-search-v7",
        content_hash=candidate.content_hash,
        projected_at=INDEXED_AT,
        physical_index="companies-v7",
    )

    stale_source = RecordingSource(source_data())
    stale = CompanyProjector(
        source=stale_source,
        state=RecordingStateStore(current),
        projection_name="company-search",
        projection_version="company-search-v7",
    ).prepare(COMPANY_ID, observed_entity_version=183, indexed_at=INDEXED_AT)
    assert stale.disposition is ProjectionDisposition.STALE
    assert stale.projection is None
    assert stale_source.loaded == []

    duplicate_source = RecordingSource(source_data())
    duplicate = CompanyProjector(
        source=duplicate_source,
        state=RecordingStateStore(current),
        projection_name="company-search",
        projection_version="company-search-v7",
    ).prepare(COMPANY_ID, observed_entity_version=184, indexed_at=INDEXED_AT)
    assert duplicate.disposition is ProjectionDisposition.DUPLICATE
    assert duplicate.projection is None
    assert duplicate_source.loaded == [COMPANY_ID]

    changed_source = RecordingSource(
        replace(source_data(), lifecycle_status="inactive")
    )
    repaired = CompanyProjector(
        source=changed_source,
        state=RecordingStateStore(current),
        projection_name="company-search",
        projection_version="company-search-v7",
    ).prepare(COMPANY_ID, observed_entity_version=184, indexed_at=INDEXED_AT)
    assert repaired.disposition is ProjectionDisposition.REPAIR
    assert repaired.projection is not None
    assert repaired.projection.document["status"] == "inactive"

    lagging_source = RecordingSource(replace(source_data(), entity_version=183))
    not_ready = CompanyProjector(
        source=lagging_source,
        state=RecordingStateStore(None),
        projection_name="company-search",
        projection_version="company-search-v7",
    ).prepare(COMPANY_ID, observed_entity_version=184, indexed_at=INDEXED_AT)
    assert not_ready.disposition is ProjectionDisposition.SOURCE_NOT_READY
    assert not_ready.projection is None
