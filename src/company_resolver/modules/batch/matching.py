import importlib
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Literal, Protocol, cast

from company_resolver.modules.batch.model import BatchRecord, BatchSnapshot, PairMatch


class _ArrowTableFactory(Protocol):
    def from_pylist(self, mapping: object) -> object: ...


class _ArrowModule(Protocol):
    Table: _ArrowTableFactory


def _arrow_module() -> _ArrowModule:
    return cast(_ArrowModule, importlib.import_module("pyarrow"))


class DuckDBSplinkMatcher:
    @property
    def backend(self) -> Literal["duckdb"]:
        return "duckdb"

    def __init__(self, *, prediction_threshold: float) -> None:
        if not 0.0 <= prediction_threshold <= 1.0:
            raise ValueError("prediction threshold must be between zero and one")
        self._prediction_threshold = prediction_threshold

    def preflight(self) -> None:
        try:
            importlib.import_module("duckdb")
            importlib.import_module("splink")
        except ImportError as error:
            raise RuntimeError(
                "DuckDB/Splink dependencies are unavailable; run the locked batch environment"
            ) from error

    def match(self, snapshot: BatchSnapshot, *, random_seed: int) -> tuple[PairMatch, ...]:
        del random_seed
        if len(snapshot.records) < 2:
            return ()
        self.preflight()

        from splink import DuckDBAPI, Linker  # pyright: ignore[reportUnknownVariableType]

        pa = _arrow_module()
        table = cast(
            Any,
            pa.Table.from_pylist([self.record_to_row(record) for record in snapshot.records]),
        )
        linker = Linker(  # pyright: ignore[reportUnknownVariableType, reportCallIssue]
            table,
            self.settings(),
            DuckDBAPI(),  # pyright: ignore[reportUnknownVariableType]
            set_up_basic_logging=False,
        )
        prediction_frame = linker.inference.predict(  # pyright: ignore[reportUnknownMemberType]
            threshold_match_probability=self._prediction_threshold
        )
        raw_rows: list[dict[str, Any]] = prediction_frame.as_record_dict()  # pyright: ignore[reportUnknownMemberType]
        matches = tuple(self.pair_match(row) for row in raw_rows)
        return tuple(
            sorted(matches, key=lambda item: (item.left_record_key, item.right_record_key))
        )

    @staticmethod
    def record_to_row(record: BatchRecord) -> dict[str, object]:
        return {
            "unique_id": record.record_key,
            "record_kind": record.record_kind,
            "residency_partition": record.residency_partition,
            "security_classification": record.security_classification,
            "normalized_name": record.normalized_name,
            "jurisdiction_code": record.jurisdiction_code,
            "registration_id": record.registration_id,
            "lei": record.lei,
            "bank_golden_key": record.bank_golden_key,
            "domain": record.domain,
            "locality": record.locality,
            "postal_code": record.postal_code,
        }

    @staticmethod
    def settings() -> dict[str, object]:
        from splink.comparison_library import (  # pyright: ignore[reportUnknownVariableType]
            ExactMatch,
            JaroWinklerAtThresholds,
        )

        name_comparison = JaroWinklerAtThresholds(  # pyright: ignore[reportUnknownVariableType]
            "normalized_name", [0.95, 0.85]
        ).configure(
            m_probabilities=[0.80, 0.10, 0.05, 0.05],
            u_probabilities=[0.001, 0.004, 0.020, 0.975],
        )
        exact_probabilities: dict[str, tuple[list[float], list[float]]] = {
            "residency_partition": ([0.99, 0.01], [0.50, 0.50]),
            "jurisdiction_code": ([0.95, 0.05], [0.10, 0.90]),
            "registration_id": ([0.99, 0.01], [0.0001, 0.9999]),
            "lei": ([0.995, 0.005], [0.00001, 0.99999]),
            "bank_golden_key": ([0.995, 0.005], [0.00001, 0.99999]),
            "domain": ([0.90, 0.10], [0.001, 0.999]),
            "locality": ([0.75, 0.25], [0.05, 0.95]),
            "postal_code": ([0.85, 0.15], [0.02, 0.98]),
        }
        comparisons: list[object] = [name_comparison]
        for column, (m_probabilities, u_probabilities) in exact_probabilities.items():
            comparison = ExactMatch(column).configure(  # pyright: ignore[reportUnknownVariableType]
                m_probabilities=m_probabilities,
                u_probabilities=u_probabilities,
            )
            comparisons.append(comparison)

        return {
            "link_type": "dedupe_only",
            "unique_id_column_name": "unique_id",
            "comparisons": comparisons,
            "blocking_rules_to_generate_predictions": [
                (
                    "l.registration_id = r.registration_id "
                    "AND l.registration_id IS NOT NULL "
                    "AND l.residency_partition = r.residency_partition"
                ),
                (
                    "l.lei = r.lei AND l.lei IS NOT NULL "
                    "AND l.residency_partition = r.residency_partition"
                ),
                (
                    "l.bank_golden_key = r.bank_golden_key "
                    "AND l.bank_golden_key IS NOT NULL "
                    "AND l.residency_partition = r.residency_partition"
                ),
                (
                    "l.domain = r.domain AND l.domain IS NOT NULL "
                    "AND l.residency_partition = r.residency_partition"
                ),
                (
                    "substr(l.normalized_name, 1, 4) = substr(r.normalized_name, 1, 4) "
                    "AND l.jurisdiction_code = r.jurisdiction_code "
                    "AND l.residency_partition = r.residency_partition "
                    "AND l.normalized_name IS NOT NULL"
                ),
            ],
            "probability_two_random_records_match": 0.0001,
            "retain_matching_columns": True,
            "retain_intermediate_calculation_columns": True,
            "additional_columns_to_retain": ["record_kind"],
        }

    @staticmethod
    def pair_match(row: Mapping[str, Any]) -> PairMatch:
        evidence = {
            key: value
            for key, value in row.items()
            if key.startswith(("gamma_", "bf_")) or key == "match_key"
        }
        return PairMatch(
            left_record_key=str(row["unique_id_l"]),
            right_record_key=str(row["unique_id_r"]),
            match_probability=float(row["match_probability"]),
            match_weight=float(row["match_weight"]),
            evidence=MappingProxyType(evidence),
        )
