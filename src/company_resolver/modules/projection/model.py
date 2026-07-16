import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from hashlib import sha256
from typing import cast
from uuid import UUID

from company_resolver.domain.errors import DomainValidationError
from company_resolver.domain.model import IdentifierVerification

JsonObject = dict[str, object]


def _required(label: str, value: str) -> None:
    if not value.strip():
        raise DomainValidationError(f"{label} is required")


def _iso_datetime(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise DomainValidationError("projection timestamps must be timezone-aware")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _sorted_unique(values: Iterable[str]) -> list[str]:
    return sorted({value for value in values if value})


def _canonical_bytes(document: Mapping[str, object]) -> bytes:
    return json.dumps(
        document,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


@dataclass(frozen=True, slots=True)
class CompanyName:
    name_type: str
    value: str
    normalized: str
    compact: str | None
    token_sorted: str | None
    language_code: str | None
    script_code: str | None
    transliteration_method: str | None
    is_preferred: bool

    def __post_init__(self) -> None:
        _required("name type", self.name_type)
        _required("name value", self.value)
        _required("normalized name", self.normalized)


@dataclass(frozen=True, slots=True)
class CompanyIdentifier:
    identifier_type: str
    authority: str | None
    jurisdiction_code: str | None
    value: str
    check_status: str | None
    verification_status: IdentifierVerification
    is_authoritative: bool

    def __post_init__(self) -> None:
        _required("identifier type", self.identifier_type)
        _required("identifier value", self.value)


@dataclass(frozen=True, slots=True)
class CompanyDomain:
    value: str
    registrable_domain: str
    verification_status: str
    is_group_domain: bool
    is_service_provider: bool

    def __post_init__(self) -> None:
        _required("domain", self.value)
        _required("registrable domain", self.registrable_domain)
        _required("domain verification status", self.verification_status)


@dataclass(frozen=True, slots=True)
class CompanyAddress:
    address_type: str
    normalized: str
    components: Mapping[str, object]
    country_code: str | None
    city: str | None
    postal_code: str | None
    verification_status: str

    def __post_init__(self) -> None:
        _required("address type", self.address_type)
        _required("normalized address", self.normalized)
        _required("address verification status", self.verification_status)


@dataclass(frozen=True, slots=True)
class RelationshipCount:
    scope: str
    direction: str | None
    relationship_type: str
    record_type: str | None
    count: int

    def __post_init__(self) -> None:
        _required("relationship scope", self.scope)
        _required("relationship type", self.relationship_type)
        if self.count < 1:
            raise DomainValidationError("relationship count must be positive")


@dataclass(frozen=True, slots=True)
class IdentityConfidenceSummary:
    assignment_count: int
    confidence_bands: tuple[tuple[str, int], ...] = field(default_factory=tuple)
    probability_min: float | None = None
    probability_max: float | None = None
    probability_average: float | None = None

    def __post_init__(self) -> None:
        if self.assignment_count < 0:
            raise DomainValidationError("assignment count cannot be negative")
        if any(not band.strip() or count < 1 for band, count in self.confidence_bands):
            raise DomainValidationError("confidence bands require a name and positive count")
        for probability in (
            self.probability_min,
            self.probability_max,
            self.probability_average,
        ):
            if probability is not None and not 0 <= probability <= 1:
                raise DomainValidationError("identity confidence probabilities must be in [0, 1]")


@dataclass(frozen=True, slots=True)
class CompanyProjectionSourceData:
    company_id: UUID
    entity_version: int
    preferred_name: str
    jurisdiction_code: str | None
    legal_form_code: str | None
    lifecycle_status: str
    incorporated_on: date | None
    dissolved_on: date | None
    retired_at: datetime | None
    merged_into_company_id: UUID | None
    residency_partition: str
    security_classification: str
    updated_at: datetime
    names: tuple[CompanyName, ...] = field(default_factory=tuple)
    identifiers: tuple[CompanyIdentifier, ...] = field(default_factory=tuple)
    domains: tuple[CompanyDomain, ...] = field(default_factory=tuple)
    addresses: tuple[CompanyAddress, ...] = field(default_factory=tuple)
    source_systems: tuple[str, ...] = field(default_factory=tuple)
    relationship_counts: tuple[RelationshipCount, ...] = field(default_factory=tuple)
    identity_confidence: IdentityConfidenceSummary = field(
        default_factory=lambda: IdentityConfidenceSummary(assignment_count=0)
    )

    def __post_init__(self) -> None:
        if self.entity_version < 1:
            raise DomainValidationError("entity version must be positive")
        _required("preferred name", self.preferred_name)
        _required("lifecycle status", self.lifecycle_status)
        _required("residency partition", self.residency_partition)
        _required("security classification", self.security_classification)
        _iso_datetime(self.updated_at)


@dataclass(frozen=True, slots=True)
class CompanyProjection:
    company_id: UUID
    entity_version: int
    projection_version: str
    indexed_at: datetime
    content_hash: bytes
    _canonical_document: bytes = field(repr=False)

    @property
    def document(self) -> JsonObject:
        return cast(JsonObject, json.loads(self._canonical_document))


def build_company_projection(
    source: CompanyProjectionSourceData,
    *,
    projection_version: str,
    indexed_at: datetime,
) -> CompanyProjection:
    _required("projection version", projection_version)
    indexed_at_value = _iso_datetime(indexed_at)

    names = sorted(
        source.names,
        key=lambda item: (
            not item.is_preferred,
            item.name_type.casefold(),
            item.normalized.casefold(),
            item.value.casefold(),
            item.language_code or "",
            item.script_code or "",
            item.transliteration_method or "",
        ),
    )
    identifiers = sorted(
        source.identifiers,
        key=lambda item: (
            item.identifier_type.casefold(),
            item.value.casefold(),
            item.authority or "",
            item.jurisdiction_code or "",
        ),
    )
    domains = sorted(
        source.domains,
        key=lambda item: (item.value.casefold(), item.registrable_domain.casefold()),
    )
    addresses = sorted(
        source.addresses,
        key=lambda item: (
            item.address_type.casefold(),
            item.normalized.casefold(),
            item.country_code or "",
            item.city or "",
            item.postal_code or "",
        ),
    )
    relationships = sorted(
        source.relationship_counts,
        key=lambda item: (
            item.scope.casefold(),
            item.direction or "",
            item.relationship_type.casefold(),
            item.record_type or "",
        ),
    )

    preferred_normalized = next(
        (item.normalized for item in names if item.is_preferred),
        None,
    )
    aliases_flat = _sorted_unique(
        item.normalized for item in names if not item.is_preferred
    )
    native_names = _sorted_unique(
        item.value
        for item in names
        if item.script_code is not None
        and item.script_code.casefold() != "latn"
        and item.transliteration_method is None
    )
    transliterated_names = _sorted_unique(
        item.value
        for item in names
        if item.transliteration_method is not None
        or item.name_type.casefold() == "transliterated"
    )
    countries = _sorted_unique(
        item.country_code for item in addresses if item.country_code is not None
    )
    cities = _sorted_unique(
        item.city.casefold() for item in addresses if item.city is not None
    )
    postal_codes = _sorted_unique(
        item.postal_code.casefold() for item in addresses if item.postal_code is not None
    )
    address_search = _sorted_unique(item.normalized for item in addresses)

    keyword_values: list[str] = [
        str(source.company_id),
        source.lifecycle_status,
        source.residency_partition,
        source.security_classification,
    ]
    keyword_values.extend(
        value
        for value in (
            source.jurisdiction_code,
            source.legal_form_code,
        )
        if value is not None
    )
    for item in names:
        keyword_values.append(item.normalized)
        if item.compact is not None:
            keyword_values.append(item.compact)
    keyword_values.extend(item.value for item in identifiers)
    for item in domains:
        keyword_values.extend((item.value, item.registrable_domain))
    keyword_values.extend(countries)
    keyword_values.extend(postal_codes)
    keyword_values.extend(source.source_systems)
    exact_keywords = _sorted_unique(value.casefold() for value in keyword_values)
    source_systems = _sorted_unique(source.source_systems)
    lei_values = _sorted_unique(
        item.value for item in identifiers if item.identifier_type.casefold() == "lei"
    )
    registration_values = _sorted_unique(
        item.value
        for item in identifiers
        if item.identifier_type.casefold()
        in {"registration", "registration_number", "company_number", "business_number"}
    )
    domain_values = _sorted_unique(item.value for item in domains)

    document_without_hash: JsonObject = {
        "company_id": str(source.company_id),
        "entity_version": source.entity_version,
        "projection_version": projection_version,
        "preferred_name": source.preferred_name,
        "preferred_name_normalized": preferred_normalized,
        "names": [
            {
                "type": item.name_type,
                "value": item.value,
                "normalized": item.normalized,
                "compact": item.compact,
                "token_sorted": item.token_sorted,
                "language": item.language_code,
                "script": item.script_code,
                "transliteration_method": item.transliteration_method,
                "preferred": item.is_preferred,
            }
            for item in names
        ],
        "aliases_flat": aliases_flat,
        "native_names": native_names,
        "transliterated_names": transliterated_names,
        "exact_keywords": exact_keywords,
        "source_systems": source_systems,
        "lei_values": lei_values,
        "registration_values": registration_values,
        "domain_values": domain_values,
        "identifiers": [
            {
                "type": item.identifier_type,
                "authority": item.authority,
                "jurisdiction": item.jurisdiction_code,
                "value": item.value,
                "check_status": item.check_status,
                "verification_status": item.verification_status.value,
                "authoritative": item.is_authoritative,
            }
            for item in identifiers
        ],
        "domains": [
            {
                "value": item.value,
                "registrable_domain": item.registrable_domain,
                "verification_status": item.verification_status,
                "group_domain": item.is_group_domain,
                "service_provider": item.is_service_provider,
            }
            for item in domains
        ],
        "addresses": [
            {
                "type": item.address_type,
                "normalized": item.normalized,
                "components": dict(sorted(item.components.items())),
                "country": item.country_code,
                "city": item.city,
                "postal_code": item.postal_code,
                "verification_status": item.verification_status,
            }
            for item in addresses
        ],
        "countries": countries,
        "cities": cities,
        "postal_codes": postal_codes,
        "address_search": address_search,
        "jurisdiction_code": source.jurisdiction_code,
        "legal_form": source.legal_form_code,
        "status": source.lifecycle_status,
        "incorporated_on": (
            source.incorporated_on.isoformat() if source.incorporated_on is not None else None
        ),
        "dissolved_on": (
            source.dissolved_on.isoformat() if source.dissolved_on is not None else None
        ),
        "retired": source.retired_at is not None,
        "merged_into_company_id": (
            str(source.merged_into_company_id)
            if source.merged_into_company_id is not None
            else None
        ),
        "security_tags": [source.security_classification],
        "residency_partition": source.residency_partition,
        "relationship_counts": [
            {
                "scope": item.scope,
                "direction": item.direction,
                "type": item.relationship_type,
                "record_type": item.record_type,
                "count": item.count,
            }
            for item in relationships
        ],
        "identity_confidence": {
            "assignment_count": source.identity_confidence.assignment_count,
            "bands": dict(sorted(source.identity_confidence.confidence_bands)),
            "probability_min": source.identity_confidence.probability_min,
            "probability_max": source.identity_confidence.probability_max,
            "probability_average": source.identity_confidence.probability_average,
        },
        "updated_at": _iso_datetime(source.updated_at),
    }
    content_hash = sha256(_canonical_bytes(document_without_hash)).digest()
    document = {
        **document_without_hash,
        "indexed_at": indexed_at_value,
        "content_hash": content_hash.hex(),
    }
    return CompanyProjection(
        company_id=source.company_id,
        entity_version=source.entity_version,
        projection_version=projection_version,
        indexed_at=indexed_at,
        content_hash=content_hash,
        _canonical_document=_canonical_bytes(document),
    )
