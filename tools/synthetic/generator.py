import random
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import orjson
import yaml


@dataclass(frozen=True, slots=True)
class SyntheticProfile:
    name: str
    source_record_count: int
    seed_offset: int


@dataclass(frozen=True, slots=True)
class SyntheticSourceRecord:
    record_id: str
    source_system: str
    native_key: str
    residency_partition: str
    payload: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class OracleCase:
    case_id: str
    case_type: str
    record_ids: tuple[str, ...]
    expected: str


@dataclass(frozen=True, slots=True)
class SyntheticCorpus:
    generator_version: str
    profile_name: str
    seed: int
    source_records: tuple[SyntheticSourceRecord, ...]
    oracle_cases: tuple[OracleCase, ...]


class SyntheticGenerator:
    def __init__(self, *, seed: int, fixture_path: str | Path | None = None) -> None:
        self._seed = seed
        self._fixture_path = (
            Path(fixture_path)
            if fixture_path is not None
            else Path(__file__).with_name("fixtures") / "oracle_cases.json"
        )

    def generate(self, profile: SyntheticProfile) -> SyntheticCorpus:
        fixture = self._load_fixture()
        records = list(fixture[0])
        if profile.source_record_count < len(records):
            raise ValueError("synthetic profile is smaller than the required oracle fixture")
        randomizer = random.Random(self._seed + profile.seed_offset)  # noqa: S311
        source_systems = ("registry", "kyc", "crm", "payments")
        residencies = ("UK", "EU")
        legal_forms = ("Ltd", "plc", "LLC", "GmbH")
        industries = ("Bank", "Trading", "Technology", "Services", "Holdings")
        prefixes = ("Acme", "Northstar", "Atlas", "Meridian", "Pioneer", "Summit")

        for index in range(len(records), profile.source_record_count):
            registration = f"{index + 100000:08d}"
            prefix = randomizer.choice(prefixes)
            industry = randomizer.choice(industries)
            legal_form = randomizer.choice(legal_forms)
            source_system = randomizer.choice(source_systems)
            residency = randomizer.choice(residencies)
            payload: dict[str, object] = {
                "legal_name": f"{prefix} {industry} {legal_form}",
                "jurisdiction_code": "GB" if residency == "UK" else "DE",
                "identifiers": [
                    {
                        "type": "registration_number",
                        "authority": "synthetic_registry",
                        "jurisdiction": "GB" if residency == "UK" else "DE",
                        "value": registration,
                        "verified": True,
                    }
                ],
                "domains": [f"{prefix.casefold()}{index}.example.com"],
                "addresses": [
                    {
                        "street": f"{index % 500 + 1} Example Street",
                        "city": "London" if residency == "UK" else "Berlin",
                        "postal_code": f"{index % 90000 + 10000}",
                        "country": "GB" if residency == "UK" else "DE",
                    }
                ],
            }
            records.append(
                SyntheticSourceRecord(
                    record_id=f"synthetic-{profile.name}-{index:06d}",
                    source_system=source_system,
                    native_key=f"{profile.name.upper()}-{index:06d}",
                    residency_partition=residency,
                    payload=MappingProxyType(payload),
                )
            )

        return SyntheticCorpus(
            generator_version="synthetic-v1",
            profile_name=profile.name,
            seed=self._seed + profile.seed_offset,
            source_records=tuple(records),
            oracle_cases=fixture[1],
        )

    def _load_fixture(
        self,
    ) -> tuple[tuple[SyntheticSourceRecord, ...], tuple[OracleCase, ...]]:
        document = cast(dict[str, object], orjson.loads(self._fixture_path.read_bytes()))
        raw_records = cast(list[object], document["records"])
        raw_cases = cast(list[object], document["oracle_cases"])
        records = tuple(
            SyntheticSourceRecord(
                record_id=str(item["record_id"]),
                source_system=str(item["source_system"]),
                native_key=str(item["native_key"]),
                residency_partition=str(item["residency"]),
                payload=MappingProxyType(cast(dict[str, object], item["payload"])),
            )
            for raw_item in raw_records
            for item in (cast(dict[str, object], raw_item),)
        )
        cases = tuple(
            OracleCase(
                case_id=str(item["case_id"]),
                case_type=str(item["case_type"]),
                record_ids=tuple(str(value) for value in cast(list[object], item["record_ids"])),
                expected=str(item["expected"]),
            )
            for raw_item in raw_cases
            for item in (cast(dict[str, object], raw_item),)
        )
        return records, cases


def load_profiles(path: str | Path) -> dict[str, SyntheticProfile]:
    loaded: Any = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError("synthetic profiles must contain a mapping")
    document = cast(dict[str, object], loaded)
    raw_profiles = cast(dict[str, object], document["profiles"])
    return {
        name: SyntheticProfile(
            name=name,
            source_record_count=int(str(cast(dict[str, object], settings)["source_record_count"])),
            seed_offset=int(str(cast(dict[str, object], settings)["seed_offset"])),
        )
        for name, settings in raw_profiles.items()
    }
