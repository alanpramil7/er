from datetime import UTC, datetime
from hashlib import sha256
from types import MappingProxyType
from uuid import uuid4

import pytest

from company_resolver.modules.normalization.model import (
    NormalizedAttribute,
    NormalizedCompanyRecord,
)

pytestmark = pytest.mark.contract


def normalized_record() -> NormalizedCompanyRecord:
    source_record_id = uuid4()
    return NormalizedCompanyRecord(
        source_record_id=source_record_id,
        normalization_version="normalization-v1",
        attributes=(
            NormalizedAttribute(
                source_record_id=source_record_id,
                attribute_type="name",
                source_field="legal_name",
                raw_value="Acme plc",
                raw_value_hash=sha256(b'"Acme plc"').digest(),
                normalized_value=MappingProxyType({"diacritic_folded": "acme plc"}),
                normalization_version="normalization-v1",
                verification_status="not_applicable",
                parsing_status="parsed",
                warnings=(),
                observed_at=datetime.now(UTC),
            ),
        ),
    )


def test_normalized_record_is_immutable_at_public_seam() -> None:
    record = normalized_record()

    with pytest.raises((AttributeError, TypeError)):
        record.attributes = ()  # type: ignore[misc]
    with pytest.raises(TypeError):
        record.attributes[0].normalized_value["changed"] = True  # type: ignore[index]
