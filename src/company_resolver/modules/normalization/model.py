from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class NormalizationContext:
    jurisdiction_code: str | None
    default_phone_region: str | None


@dataclass(frozen=True, slots=True)
class NormalizationInput:
    source_record_id: UUID
    payload: Mapping[str, object]
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class NormalizedAttribute:
    source_record_id: UUID
    attribute_type: str
    source_field: str
    raw_value: object
    raw_value_hash: bytes
    normalized_value: Mapping[str, object]
    normalization_version: str
    verification_status: str
    parsing_status: str
    warnings: tuple[str, ...]
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class NormalizedCompanyRecord:
    source_record_id: UUID
    normalization_version: str
    attributes: tuple[NormalizedAttribute, ...]


class NormalizedAttributeStore(Protocol):
    def persist(self, record: NormalizedCompanyRecord) -> int: ...

    def attributes_for(self, source_record_id: UUID) -> tuple[NormalizedAttribute, ...]: ...
