import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

import icu  # pyright: ignore[reportMissingTypeStubs]
import orjson
import phonenumbers
import yaml
from publicsuffix2 import PublicSuffixList  # pyright: ignore[reportMissingTypeStubs]

from company_resolver.modules.normalization.model import (
    NormalizationContext,
    NormalizationInput,
    NormalizedAttribute,
    NormalizedCompanyRecord,
)


class _Transliterator(Protocol):
    def transliterate(self, value: str) -> str: ...


class _TransliteratorFactory(Protocol):
    def createInstance(self, method: str) -> _Transliterator: ...


class _IcuModule(Protocol):
    Transliterator: _TransliteratorFactory


class _PublicSuffixLookup(Protocol):
    def get_sld(self, domain: str, wildcard: bool = True, strict: bool = False) -> str | None: ...


class NormalizationModule:
    def __init__(
        self,
        *,
        version: str,
        legal_forms: Mapping[str, tuple[str, ...]],
        identifier_patterns: Mapping[str, re.Pattern[str]],
        public_suffix_list: _PublicSuffixLookup,
        transliteration_method: str,
        transliteration_version: str,
        generic_email_domains: frozenset[str],
        shared_service_domains: frozenset[str],
    ) -> None:
        self._version = version
        self._legal_forms = legal_forms
        self._identifier_patterns = identifier_patterns
        self._public_suffix_list = public_suffix_list
        self._transliteration_method = transliteration_method
        self._transliteration_version = transliteration_version
        icu_module = cast(_IcuModule, icu)
        self._transliterator = icu_module.Transliterator.createInstance(transliteration_method)
        self._generic_email_domains = generic_email_domains
        self._shared_service_domains = shared_service_domains

    @classmethod
    def from_config_directory(cls, directory: str | Path) -> "NormalizationModule":
        root = Path(directory)
        normalization = cls._load_yaml(root / "normalization-v1.yaml")
        legal_form_document = cls._load_yaml(root / "legal-forms-v1.yaml")
        identifier_document = cls._load_yaml(root / "identifiers-v1.yaml")

        transliteration = cast(dict[str, object], normalization["transliteration"])
        raw_legal_forms = cast(dict[str, object], legal_form_document["jurisdictions"])
        legal_forms = {
            jurisdiction: tuple(str(item).casefold() for item in cast(list[object], values))
            for jurisdiction, values in raw_legal_forms.items()
        }
        raw_identifier_types = cast(dict[str, object], identifier_document["identifier_types"])
        identifier_patterns = {
            identifier_type: re.compile(str(cast(dict[str, object], settings)["pattern"]))
            for identifier_type, settings in raw_identifier_types.items()
        }
        public_suffix_factory = cast(Callable[[object], object], PublicSuffixList)
        with (root / "public-suffixes-v1.dat").open(encoding="utf-8") as suffix_file:
            public_suffix_list = cast(_PublicSuffixLookup, public_suffix_factory(suffix_file))

        return cls(
            version=str(normalization["version"]),
            legal_forms=MappingProxyType(legal_forms),
            identifier_patterns=MappingProxyType(identifier_patterns),
            public_suffix_list=public_suffix_list,
            transliteration_method=str(transliteration["method"]),
            transliteration_version=str(transliteration["version"]),
            generic_email_domains=frozenset(
                str(item).casefold()
                for item in cast(list[object], normalization["generic_email_domains"])
            ),
            shared_service_domains=frozenset(
                str(item).casefold()
                for item in cast(list[object], normalization["shared_service_domains"])
            ),
        )

    def normalize(
        self, record: NormalizationInput, context: NormalizationContext
    ) -> NormalizedCompanyRecord:
        attributes: list[NormalizedAttribute] = []
        attributes.extend(self._normalize_names(record, context))
        attributes.extend(self._normalize_identifiers(record))
        attributes.extend(self._normalize_domains(record))
        attributes.extend(self._normalize_addresses(record))
        attributes.extend(self._normalize_phones(record, context))
        return NormalizedCompanyRecord(
            source_record_id=record.source_record_id,
            normalization_version=self._version,
            attributes=tuple(attributes),
        )

    def _normalize_names(
        self, record: NormalizationInput, context: NormalizationContext
    ) -> Iterable[NormalizedAttribute]:
        names: list[tuple[str, object, str]] = []
        legal_name = record.payload.get("legal_name")
        if legal_name is not None:
            names.append(("legal_name", legal_name, "legal"))
        raw_names = record.payload.get("names", ())
        if isinstance(raw_names, list):
            for index, item in enumerate(cast(list[object], raw_names)):
                if isinstance(item, Mapping):
                    item_mapping = cast(Mapping[str, object], item)
                    value = item_mapping.get("value")
                    name_type = str(item_mapping.get("type", "alias"))
                else:
                    value = item
                    name_type = "alias"
                if value is not None:
                    names.append((f"names[{index}]", value, name_type))

        return tuple(
            self._attribute(
                record,
                attribute_type="name",
                source_field=source_field,
                raw_value=raw,
                normalized=self._name_value(str(raw), context.jurisdiction_code, name_type),
                verification_status="not_applicable",
                parsing_status="parsed",
                warnings=(),
            )
            for source_field, raw, name_type in names
        )

    def _name_value(
        self, raw: str, jurisdiction_code: str | None, name_type: str
    ) -> Mapping[str, object]:
        nfkc = self._space_normalize(unicodedata.normalize("NFKC", raw))
        casefolded = nfkc.casefold()
        punctuation_normalized = self._punctuation_normalize(casefolded)
        diacritic_folded = self._fold_diacritics(punctuation_normalized)
        tokens = tuple(re.findall(r"[^\W_]+", diacritic_folded, flags=re.UNICODE))
        suffix, without_suffix = self._legal_suffix(tokens, jurisdiction_code)
        acronym = "".join(token[0] for token in without_suffix if token)
        transliterated = self._space_normalize(str(self._transliterator.transliterate(nfkc)))
        transliterations: tuple[Mapping[str, object], ...] = ()
        if transliterated and transliterated.casefold() != nfkc.casefold():
            transliterations = (
                MappingProxyType(
                    {
                        "method": self._transliteration_method,
                        "version": self._transliteration_version,
                        "value": self._fold_diacritics(
                            self._punctuation_normalize(transliterated.casefold())
                        ),
                    }
                ),
            )
        abbreviation_variants = self._abbreviation_variants(without_suffix, suffix)
        value: dict[str, object] = {
            "name_type": name_type,
            "nfkc": nfkc,
            "casefolded": casefolded,
            "punctuation_normalized": punctuation_normalized,
            "diacritic_preserving": punctuation_normalized,
            "diacritic_folded": diacritic_folded,
            "compact": "".join(tokens),
            "tokens": tokens,
            "token_sorted": " ".join(sorted(tokens)),
            "legal_suffix": suffix,
            "without_legal_suffix": " ".join(without_suffix),
            "acronym": acronym,
            "abbreviation_variants": abbreviation_variants,
            "script_code": self._script_code(nfkc),
            "transliterations": transliterations,
        }
        return MappingProxyType(value)

    def _normalize_identifiers(self, record: NormalizationInput) -> Iterable[NormalizedAttribute]:
        raw_identifiers = record.payload.get("identifiers", ())
        if not isinstance(raw_identifiers, list):
            return ()
        attributes: list[NormalizedAttribute] = []
        for index, raw_item in enumerate(cast(list[object], raw_identifiers)):
            if not isinstance(raw_item, Mapping):
                continue
            raw = cast(Mapping[str, object], raw_item)
            identifier_type = str(raw.get("type", "unknown")).casefold()
            raw_value = str(raw.get("value", ""))
            normalized_value = re.sub(r"[\s\-./]", "", raw_value).upper()
            pattern = self._identifier_patterns.get(identifier_type)
            format_valid = bool(pattern and pattern.fullmatch(normalized_value))
            warnings: tuple[str, ...] = ()
            if pattern is None:
                warnings = ("unknown_identifier_type",)
            elif not format_valid:
                warnings = ("identifier_format_invalid",)
            verified = bool(raw.get("verified", False))
            normalized = MappingProxyType(
                {
                    "identifier_type": identifier_type,
                    "authority": self._optional_string(raw.get("authority")),
                    "jurisdiction_code": self._optional_string(raw.get("jurisdiction")),
                    "normalized_value": normalized_value,
                    "format_valid": format_valid,
                    "verified": verified,
                }
            )
            attributes.append(
                self._attribute(
                    record,
                    attribute_type="identifier",
                    source_field=f"identifiers[{index}]",
                    raw_value=raw,
                    normalized=normalized,
                    verification_status="verified" if verified else "unverified",
                    parsing_status="parsed" if normalized_value else "failed",
                    warnings=warnings,
                )
            )
        return tuple(attributes)

    def _normalize_domains(self, record: NormalizationInput) -> Iterable[NormalizedAttribute]:
        raw_domains = record.payload.get("domains", ())
        if not isinstance(raw_domains, list):
            return ()
        attributes: list[NormalizedAttribute] = []
        for index, raw in enumerate(cast(list[object], raw_domains)):
            raw_domain = str(raw)
            parsed = urlsplit(raw_domain if "://" in raw_domain else f"//{raw_domain}")
            host = (parsed.hostname or "").rstrip(".").casefold()
            warnings: tuple[str, ...] = ()
            try:
                normalized_host = host.encode("idna").decode("ascii") if host else ""
            except UnicodeError:
                normalized_host = ""
                warnings = ("invalid_internationalized_domain",)
            registrable = (
                self._public_suffix_list.get_sld(normalized_host, strict=True)
                if normalized_host
                else None
            )
            if registrable is None and normalized_host:
                registrable = self._public_suffix_list.get_sld(normalized_host)
                warnings += ("unknown_public_suffix",)
            registrable_domain = registrable or normalized_host
            subdomain = ""
            if registrable_domain and normalized_host.endswith(registrable_domain):
                subdomain = normalized_host[: -len(registrable_domain)].rstrip(".")
            normalized = MappingProxyType(
                {
                    "normalized_host": normalized_host,
                    "registrable_domain": registrable_domain,
                    "subdomain": subdomain,
                    "is_generic_provider": registrable_domain in self._generic_email_domains,
                    "is_shared_service_provider": (
                        registrable_domain in self._shared_service_domains
                    ),
                }
            )
            attributes.append(
                self._attribute(
                    record,
                    attribute_type="domain",
                    source_field=f"domains[{index}]",
                    raw_value=raw,
                    normalized=normalized,
                    verification_status="unverified",
                    parsing_status="parsed" if normalized_host else "failed",
                    warnings=warnings,
                )
            )
        return tuple(attributes)

    def _normalize_addresses(self, record: NormalizationInput) -> Iterable[NormalizedAttribute]:
        raw_addresses = record.payload.get("addresses", ())
        if not isinstance(raw_addresses, list):
            return ()
        attributes: list[NormalizedAttribute] = []
        for index, raw in enumerate(cast(list[object], raw_addresses)):
            if isinstance(raw, Mapping):
                raw_mapping = cast(Mapping[str, object], raw)
                address_type = str(raw_mapping.get("type", "unknown"))
                components = {
                    key: self._optional_string(raw_mapping.get(key))
                    for key in (
                        "street",
                        "unit",
                        "city",
                        "region",
                        "postal_code",
                        "country",
                    )
                }
                ordered = tuple(
                    value
                    for key in (
                        "street",
                        "unit",
                        "city",
                        "region",
                        "postal_code",
                        "country",
                    )
                    if (value := components[key])
                )
                raw_text = " ".join(ordered)
            else:
                address_type = "unstructured"
                components = {}
                raw_text = str(raw)
            normalized_address = self._fold_diacritics(
                self._punctuation_normalize(
                    self._space_normalize(unicodedata.normalize("NFKC", raw_text)).casefold()
                )
            )
            normalized = MappingProxyType(
                {
                    "address_type": address_type,
                    "normalized_address": normalized_address,
                    "components": MappingProxyType(components),
                }
            )
            attributes.append(
                self._attribute(
                    record,
                    attribute_type="address",
                    source_field=f"addresses[{index}]",
                    raw_value=cast(object, raw),
                    normalized=normalized,
                    verification_status="unverified",
                    parsing_status="parsed" if normalized_address else "failed",
                    warnings=(),
                )
            )
        return tuple(attributes)

    def _normalize_phones(
        self, record: NormalizationInput, context: NormalizationContext
    ) -> Iterable[NormalizedAttribute]:
        raw_phones = record.payload.get("phones", ())
        if not isinstance(raw_phones, list):
            return ()
        attributes: list[NormalizedAttribute] = []
        for index, raw in enumerate(cast(list[object], raw_phones)):
            raw_phone = str(raw)
            warnings: tuple[str, ...] = ()
            try:
                parsed = phonenumbers.parse(raw_phone, context.default_phone_region)
                e164 = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
                possible = phonenumbers.is_possible_number(parsed)
                valid = phonenumbers.is_valid_number(parsed)
                country_code = str(parsed.country_code)
                parsing_status = "parsed"
            except phonenumbers.NumberParseException:
                e164 = None
                possible = False
                valid = False
                country_code = None
                parsing_status = "failed"
                warnings = ("phone_parse_failed",)
            normalized = MappingProxyType(
                {
                    "e164": e164,
                    "possible": possible,
                    "valid": valid,
                    "country_calling_code": country_code,
                }
            )
            attributes.append(
                self._attribute(
                    record,
                    attribute_type="phone",
                    source_field=f"phones[{index}]",
                    raw_value=raw,
                    normalized=normalized,
                    verification_status="unverified",
                    parsing_status=parsing_status,
                    warnings=warnings,
                )
            )
        return tuple(attributes)

    def _attribute(
        self,
        record: NormalizationInput,
        *,
        attribute_type: str,
        source_field: str,
        raw_value: object,
        normalized: Mapping[str, object],
        verification_status: str,
        parsing_status: str,
        warnings: tuple[str, ...],
    ) -> NormalizedAttribute:
        return NormalizedAttribute(
            source_record_id=record.source_record_id,
            attribute_type=attribute_type,
            source_field=source_field,
            raw_value=raw_value,
            raw_value_hash=sha256(orjson.dumps(raw_value, option=orjson.OPT_SORT_KEYS)).digest(),
            normalized_value=normalized,
            normalization_version=self._version,
            verification_status=verification_status,
            parsing_status=parsing_status,
            warnings=warnings,
            observed_at=record.observed_at,
        )

    def _legal_suffix(
        self, tokens: tuple[str, ...], jurisdiction_code: str | None
    ) -> tuple[str | None, tuple[str, ...]]:
        jurisdiction = (jurisdiction_code or "DEFAULT").upper()
        candidates = self._legal_forms.get(jurisdiction, self._legal_forms.get("DEFAULT", ()))
        token_text = " ".join(tokens)
        for suffix in sorted(candidates, key=lambda item: len(item.split()), reverse=True):
            if token_text == suffix:
                return suffix, ()
            if token_text.endswith(f" {suffix}"):
                return suffix, tuple(token_text[: -(len(suffix) + 1)].split())
        return None, tokens

    def _abbreviation_variants(
        self, without_suffix: tuple[str, ...], suffix: str | None
    ) -> tuple[str, ...]:
        if suffix is None:
            return ()
        base = " ".join(without_suffix)
        equivalents = sorted(
            {
                candidate
                for values in self._legal_forms.values()
                for candidate in values
                if candidate != suffix
            }
        )
        return tuple(f"{base} {candidate}".strip() for candidate in equivalents)

    @staticmethod
    def _script_code(value: str) -> str:
        scripts: set[str] = set()
        for character in value:
            if not character.isalpha():
                continue
            name = unicodedata.name(character, "")
            if "CYRILLIC" in name:
                scripts.add("Cyrl")
            elif "ARABIC" in name:
                scripts.add("Arab")
            elif "GREEK" in name:
                scripts.add("Grek")
            elif any(marker in name for marker in ("CJK", "IDEOGRAPH", "HAN")):
                scripts.add("Hani")
            elif "HIRAGANA" in name or "KATAKANA" in name:
                scripts.add("Jpan")
            elif "HANGUL" in name:
                scripts.add("Kore")
            elif "LATIN" in name:
                scripts.add("Latn")
            else:
                scripts.add("Zyyy")
        if not scripts:
            return "Zyyy"
        if len(scripts) > 1:
            return "Zyyy"
        return next(iter(scripts))

    @staticmethod
    def _space_normalize(value: str) -> str:
        return " ".join(value.strip().split())

    @classmethod
    def _punctuation_normalize(cls, value: str) -> str:
        replaced = "".join(
            " " if unicodedata.category(character).startswith(("P", "S")) else character
            for character in value
        )
        return cls._space_normalize(replaced)

    @staticmethod
    def _fold_diacritics(value: str) -> str:
        decomposed = unicodedata.normalize("NFKD", value)
        return unicodedata.normalize(
            "NFC", "".join(char for char in decomposed if unicodedata.category(char) != "Mn")
        )

    @staticmethod
    def _optional_string(value: object) -> str | None:
        if value is None:
            return None
        result = str(value).strip()
        return result or None

    @staticmethod
    def _load_yaml(path: Path) -> dict[str, object]:
        loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"normalization config {path} must contain a mapping")
        return cast(dict[str, object], loaded)
