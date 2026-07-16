from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from hypothesis import given
from hypothesis import strategies as st

from company_resolver.modules.normalization.model import (
    NormalizationContext,
    NormalizationInput,
    NormalizedAttribute,
    NormalizedCompanyRecord,
)
from company_resolver.modules.normalization.service import NormalizationModule


def normalizer() -> NormalizationModule:
    return NormalizationModule.from_config_directory("config/normalization")


def observation(payload: Mapping[str, object]) -> NormalizationInput:
    return NormalizationInput(
        source_record_id=uuid4(),
        payload=payload,
        observed_at=datetime(2026, 7, 16, tzinfo=UTC),
    )


def find_attribute(result_type: str, result: NormalizedCompanyRecord) -> NormalizedAttribute:
    return next(item for item in result.attributes if item.attribute_type == result_type)


def test_name_normalization_preserves_raw_and_generates_versioned_forms() -> None:
    result = normalizer().normalize(
        observation({"legal_name": "  ÁCME—Bank PLC  ", "jurisdiction_code": "GB"}),
        NormalizationContext(jurisdiction_code="GB", default_phone_region="GB"),
    )
    name = find_attribute("name", result)
    value = cast(Mapping[str, Any], name.normalized_value)

    assert name.raw_value == "  ÁCME—Bank PLC  "
    assert name.normalization_version == "normalization-v1"
    assert value["nfkc"] == "ÁCME—Bank PLC"
    assert value["casefolded"] == "ácme—bank plc"
    assert value["punctuation_normalized"] == "ácme bank plc"
    assert value["diacritic_folded"] == "acme bank plc"
    assert value["compact"] == "acmebankplc"
    assert value["tokens"] == ("acme", "bank", "plc")
    assert value["token_sorted"] == "acme bank plc"
    assert value["legal_suffix"] == "plc"
    assert value["without_legal_suffix"] == "acme bank"
    assert value["script_code"] == "Latn"


def test_multiscript_identifier_domain_address_and_phone_normalization() -> None:
    result = normalizer().normalize(
        observation(
            {
                "legal_name": "АКМЕ Банк",
                "jurisdiction_code": "GB",
                "identifiers": [
                    {
                        "type": "registration_number",
                        "authority": "companies_house",
                        "jurisdiction": "GB",
                        "value": " 0123-4567 ",
                        "verified": True,
                    }
                ],
                "domains": ["https://WWW.Exämple.co.uk/path?q=1"],
                "addresses": [
                    {
                        "type": "registered",
                        "street": "1  Example—Street",
                        "city": "London",
                        "postal_code": "EC2 1AA",
                        "country": "GB",
                    }
                ],
                "phones": ["+44 (0)20 7946 0958"],
            }
        ),
        NormalizationContext(jurisdiction_code="GB", default_phone_region="GB"),
    )

    name = cast(Mapping[str, Any], find_attribute("name", result).normalized_value)
    identifier = cast(Mapping[str, Any], find_attribute("identifier", result).normalized_value)
    domain = cast(Mapping[str, Any], find_attribute("domain", result).normalized_value)
    address = cast(Mapping[str, Any], find_attribute("address", result).normalized_value)
    phone = cast(Mapping[str, Any], find_attribute("phone", result).normalized_value)

    assert name["script_code"] == "Cyrl"
    assert any("akme bank" in item["value"].casefold() for item in name["transliterations"])
    assert identifier["normalized_value"] == "01234567"
    assert identifier["format_valid"] is True
    assert domain["normalized_host"] == "www.xn--exmple-cua.co.uk"
    assert domain["registrable_domain"] == "xn--exmple-cua.co.uk"
    assert address["normalized_address"] == "1 example street london ec2 1aa gb"
    assert phone["e164"] == "+442079460958"
    assert phone["valid"] is True


@given(st.text(max_size=100))
def test_unicode_normalization_is_deterministic_and_preserves_raw(value: str) -> None:
    module = normalizer()
    payload = {"legal_name": value or " "}
    context = NormalizationContext(jurisdiction_code="GB", default_phone_region="GB")

    first = module.normalize(observation(payload), context)
    second = module.normalize(observation(payload), context)

    assert first.attributes[0].raw_value == payload["legal_name"]
    assert first.attributes[0].normalized_value == second.attributes[0].normalized_value
