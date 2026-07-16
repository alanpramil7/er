import importlib
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, LiteralString, Protocol, cast
from uuid import UUID

import orjson
from psycopg import Connection
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from company_resolver.modules.batch.model import (
    BatchProposal,
    BatchRecord,
    BatchRun,
    BatchRunResult,
    BatchRunStatus,
    BatchSnapshot,
    ProposalType,
)

Row = dict[str, Any]


class _ArrowTableFactory(Protocol):
    def from_pylist(self, mapping: object, *, schema: object) -> object: ...


class _ArrowModule(Protocol):
    Table: _ArrowTableFactory

    def schema(self, fields: list[tuple[str, object]]) -> object: ...

    def string(self) -> object: ...


class _ParquetModule(Protocol):
    def write_table(self, table: object, where: Path) -> None: ...


class PostgresBatchStore:
    """Persists shadow batch metadata and exports a repeatable-read Parquet snapshot."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def completed_result(self, run_id: UUID) -> BatchRunResult | None:
        with self._connect() as connection:
            run = connection.execute(
                """
                SELECT batch_run_id, status, snapshot_reference, artifact_uri, metrics
                FROM batch_run
                WHERE batch_run_id = %s AND status = 'completed'
                """,
                (run_id,),
            ).fetchone()
            if run is None:
                return None
            proposal_rows = connection.execute(
                """
                SELECT proposal_type, source_record_id, company_id, proposed_state,
                       evidence, status
                FROM batch_proposal
                WHERE batch_run_id = %s
                ORDER BY created_at, batch_proposal_id
                """,
                (run_id,),
            ).fetchall()
        proposals = tuple(self._proposal_from_row(row) for row in proposal_rows)
        return BatchRunResult(
            batch_run_id=cast(UUID, run["batch_run_id"]),
            status=cast(BatchRunStatus, run["status"]),
            snapshot_reference=cast(str, run["snapshot_reference"]),
            artifact_uri=cast(str | None, run["artifact_uri"]),
            proposals=proposals,
            metrics=cast(Mapping[str, object], self._freeze(run["metrics"])),
        )

    def create_run(self, run: BatchRun) -> None:
        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO batch_run (
                        batch_run_id, status, backend, snapshot_reference, ruleset_version,
                        model_version, threshold_version, normalization_version, code_version,
                        random_seed, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        run.batch_run_id,
                        run.status,
                        run.backend,
                        run.snapshot_reference,
                        run.ruleset_version,
                        run.model_version,
                        run.threshold_version,
                        run.normalization_version,
                        run.code_version,
                        run.random_seed,
                        run.created_at,
                    ),
                )
        except UniqueViolation as error:
            message = f"batch run {run.batch_run_id} already exists and is not completed"
            raise ValueError(message) from error

    def export_snapshot(
        self,
        *,
        run_id: UUID,
        artifact_directory: Path,
        normalization_version: str,
    ) -> BatchSnapshot:
        with self._connect() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            source_rows = connection.execute(
                self._source_snapshot_sql(),
                (normalization_version,),
            ).fetchall()
            company_rows = connection.execute(self._company_snapshot_sql()).fetchall()
            source_cannot_link_rows = connection.execute(
                """
                SELECT source_record_id, company_id
                FROM source_company_cannot_link
                WHERE active
                ORDER BY source_record_id, company_id
                """
            ).fetchall()
            company_cannot_link_rows = connection.execute(
                """
                SELECT lower_company_id, higher_company_id
                FROM company_cannot_link
                WHERE active
                ORDER BY lower_company_id, higher_company_id
                """
            ).fetchall()

        records = tuple(self._source_record(row) for row in source_rows) + tuple(
            self._company_record(row) for row in company_rows
        )
        source_cannot_links = frozenset(
            (cast(UUID, row["source_record_id"]), cast(UUID, row["company_id"]))
            for row in source_cannot_link_rows
        )
        company_cannot_links = frozenset(
            (cast(UUID, row["lower_company_id"]), cast(UUID, row["higher_company_id"]))
            for row in company_cannot_link_rows
        )
        run_directory = (artifact_directory / str(run_id)).resolve()
        manifest_path = run_directory / "manifest.json"
        self._write_snapshot_artifacts(
            run_id=run_id,
            run_directory=run_directory,
            normalization_version=normalization_version,
            records=records,
            source_cannot_links=source_cannot_links,
            company_cannot_links=company_cannot_links,
        )
        return BatchSnapshot(
            reference=str(manifest_path),
            records=records,
            source_cannot_links=source_cannot_links,
            company_cannot_links=company_cannot_links,
        )

    def mark_running(self, run_id: UUID, started_at: datetime) -> None:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE batch_run
                SET status = 'running', started_at = %s
                WHERE batch_run_id = %s AND status = 'planned'
                """,
                (started_at, run_id),
            )
            if cursor.rowcount != 1:
                raise ValueError(f"batch run {run_id} is not planned")

    def complete_run(
        self,
        *,
        run_id: UUID,
        proposals: tuple[BatchProposal, ...],
        artifact_uri: str,
        metrics: Mapping[str, object],
        completed_at: datetime,
    ) -> None:
        with self._connect() as connection:
            for proposal in proposals:
                connection.execute(
                    """
                    INSERT INTO batch_proposal (
                        batch_run_id, proposal_type, source_record_id, company_id,
                        proposed_state, evidence, status, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, 'shadow', %s)
                    """,
                    (
                        run_id,
                        proposal.proposal_type,
                        proposal.source_record_id,
                        proposal.company_id,
                        Jsonb(self._jsonable(proposal.proposed_state)),
                        Jsonb(self._jsonable(proposal.evidence)),
                        completed_at,
                    ),
                )
            cursor = connection.execute(
                """
                UPDATE batch_run
                SET status = 'completed', artifact_uri = %s, metrics = %s, completed_at = %s
                WHERE batch_run_id = %s AND status = 'running'
                """,
                (artifact_uri, Jsonb(self._jsonable(metrics)), completed_at, run_id),
            )
            if cursor.rowcount != 1:
                raise ValueError(f"batch run {run_id} is not running")

    def fail_run(self, run_id: UUID, error: str, completed_at: datetime) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE batch_run
                SET status = 'failed', metrics = metrics || %s, completed_at = %s
                WHERE batch_run_id = %s AND status IN ('planned', 'running')
                """,
                (Jsonb({"error": error, "shadow_only": True}), completed_at, run_id),
            )

    @staticmethod
    def _source_snapshot_sql() -> LiteralString:
        return """
            SELECT
                sr.source_record_id,
                sr.residency_partition,
                sr.security_classification,
                assignment.company_id AS current_company_id,
                COALESCE(
                    MIN(attribute.normalized_value->>'diacritic_folded') FILTER (
                        WHERE attribute.attribute_type = 'name'
                          AND attribute.source_field = 'legal_name'
                    ),
                    MIN(attribute.normalized_value->>'diacritic_folded') FILTER (
                        WHERE attribute.attribute_type = 'name'
                    )
                ) AS normalized_name,
                COALESCE(
                    MIN(attribute.normalized_value->>'jurisdiction_code') FILTER (
                        WHERE attribute.attribute_type = 'identifier'
                    ),
                    MIN(attribute.normalized_value#>>'{components,country}') FILTER (
                        WHERE attribute.attribute_type = 'address'
                    )
                ) AS jurisdiction_code,
                MIN(attribute.normalized_value->>'normalized_value') FILTER (
                    WHERE attribute.attribute_type = 'identifier'
                      AND attribute.normalized_value->>'identifier_type' = 'registration_number'
                      AND attribute.verification_status = 'verified'
                ) AS registration_id,
                MIN(attribute.normalized_value->>'normalized_value') FILTER (
                    WHERE attribute.attribute_type = 'identifier'
                      AND attribute.normalized_value->>'identifier_type' = 'lei'
                      AND attribute.verification_status = 'verified'
                ) AS lei,
                MIN(attribute.normalized_value->>'normalized_value') FILTER (
                    WHERE attribute.attribute_type = 'identifier'
                      AND attribute.normalized_value->>'identifier_type' = 'bank_golden_key'
                      AND attribute.verification_status = 'verified'
                ) AS bank_golden_key,
                MIN(attribute.normalized_value->>'registrable_domain') FILTER (
                    WHERE attribute.attribute_type = 'domain'
                      AND COALESCE(
                          (attribute.normalized_value->>'is_shared_service_provider')::boolean,
                          false
                      ) = false
                ) AS domain,
                MIN(attribute.normalized_value#>>'{components,city}') FILTER (
                    WHERE attribute.attribute_type = 'address'
                ) AS locality,
                MIN(attribute.normalized_value#>>'{components,postal_code}') FILTER (
                    WHERE attribute.attribute_type = 'address'
                ) AS postal_code
            FROM source_record AS sr
            JOIN source_record_processing AS processing
              ON processing.source_record_id = sr.source_record_id
             AND processing.processing_status IN ('normalized', 'resolving', 'resolved')
             AND processing.normalization_version = %s
            JOIN source_company_attribute AS attribute
              ON attribute.source_record_id = sr.source_record_id
             AND attribute.normalization_version = processing.normalization_version
             AND attribute.parsing_status <> 'failed'
            LEFT JOIN LATERAL (
                SELECT active_assignment.company_id
                FROM source_company_assignment AS active_assignment
                WHERE active_assignment.source_record_id = sr.source_record_id
                  AND active_assignment.assignment_status = 'active'
                  AND active_assignment.valid_during @> CURRENT_TIMESTAMP
                ORDER BY active_assignment.recorded_at DESC
                LIMIT 1
            ) AS assignment ON true
            GROUP BY sr.source_record_id, sr.residency_partition,
                     sr.security_classification, assignment.company_id
            ORDER BY sr.source_record_id
        """

    @staticmethod
    def _company_snapshot_sql() -> LiteralString:
        return """
            SELECT
                company.company_id,
                company.residency_partition,
                company.security_classification,
                COALESCE(name.normalized_name, lower(version.preferred_legal_name))
                    AS normalized_name,
                version.jurisdiction_code,
                registration.normalized_value AS registration_id,
                lei.normalized_value AS lei,
                golden_key.normalized_value AS bank_golden_key,
                domain.registrable_domain AS domain,
                address.locality,
                address.postal_code
            FROM canonical_company AS company
            JOIN canonical_company_version AS version
              ON version.company_id = company.company_id
             AND version.entity_version = company.current_entity_version
            LEFT JOIN LATERAL (
                SELECT current_name.normalized_name
                FROM company_name AS current_name
                WHERE current_name.company_id = company.company_id
                  AND current_name.valid_to IS NULL
                ORDER BY current_name.is_preferred DESC, current_name.valid_from DESC
                LIMIT 1
            ) AS name ON true
            LEFT JOIN LATERAL (
                SELECT identifier.normalized_value
                FROM company_identifier AS identifier
                WHERE identifier.company_id = company.company_id
                  AND identifier.identifier_type = 'registration_number'
                  AND identifier.verification_status = 'verified'
                  AND identifier.valid_to IS NULL
                ORDER BY identifier.is_authoritative DESC, identifier.valid_from DESC
                LIMIT 1
            ) AS registration ON true
            LEFT JOIN LATERAL (
                SELECT identifier.normalized_value
                FROM company_identifier AS identifier
                WHERE identifier.company_id = company.company_id
                  AND identifier.identifier_type = 'lei'
                  AND identifier.verification_status = 'verified'
                  AND identifier.valid_to IS NULL
                ORDER BY identifier.is_authoritative DESC, identifier.valid_from DESC
                LIMIT 1
            ) AS lei ON true
            LEFT JOIN LATERAL (
                SELECT identifier.normalized_value
                FROM company_identifier AS identifier
                WHERE identifier.company_id = company.company_id
                  AND identifier.identifier_type = 'bank_golden_key'
                  AND identifier.verification_status = 'verified'
                  AND identifier.valid_to IS NULL
                ORDER BY identifier.is_authoritative DESC, identifier.valid_from DESC
                LIMIT 1
            ) AS golden_key ON true
            LEFT JOIN LATERAL (
                SELECT current_domain.registrable_domain
                FROM company_domain AS current_domain
                WHERE current_domain.company_id = company.company_id
                  AND current_domain.valid_to IS NULL
                  AND NOT current_domain.is_service_provider
                ORDER BY current_domain.valid_from DESC
                LIMIT 1
            ) AS domain ON true
            LEFT JOIN LATERAL (
                SELECT current_address.locality, current_address.postal_code
                FROM company_address AS current_address
                WHERE current_address.company_id = company.company_id
                  AND current_address.valid_to IS NULL
                ORDER BY current_address.valid_from DESC
                LIMIT 1
            ) AS address ON true
            WHERE company.retired_at IS NULL
              AND company.merged_into_company_id IS NULL
            ORDER BY company.company_id
        """

    @staticmethod
    def _source_record(row: Row) -> BatchRecord:
        source_record_id = cast(UUID, row["source_record_id"])
        return BatchRecord(
            record_key=f"source:{source_record_id}",
            record_kind="source",
            source_record_id=source_record_id,
            company_id=None,
            current_company_id=cast(UUID | None, row["current_company_id"]),
            residency_partition=cast(str, row["residency_partition"]),
            security_classification=cast(str, row["security_classification"]),
            normalized_name=cast(str | None, row["normalized_name"]),
            jurisdiction_code=cast(str | None, row["jurisdiction_code"]),
            registration_id=cast(str | None, row["registration_id"]),
            lei=cast(str | None, row["lei"]),
            bank_golden_key=cast(str | None, row["bank_golden_key"]),
            domain=cast(str | None, row["domain"]),
            locality=cast(str | None, row["locality"]),
            postal_code=cast(str | None, row["postal_code"]),
        )

    @staticmethod
    def _company_record(row: Row) -> BatchRecord:
        company_id = cast(UUID, row["company_id"])
        return BatchRecord(
            record_key=f"company:{company_id}",
            record_kind="company",
            source_record_id=None,
            company_id=company_id,
            current_company_id=None,
            residency_partition=cast(str, row["residency_partition"]),
            security_classification=cast(str, row["security_classification"]),
            normalized_name=cast(str | None, row["normalized_name"]),
            jurisdiction_code=cast(str | None, row["jurisdiction_code"]),
            registration_id=cast(str | None, row["registration_id"]),
            lei=cast(str | None, row["lei"]),
            bank_golden_key=cast(str | None, row["bank_golden_key"]),
            domain=cast(str | None, row["domain"]),
            locality=cast(str | None, row["locality"]),
            postal_code=cast(str | None, row["postal_code"]),
        )

    @classmethod
    def _write_snapshot_artifacts(
        cls,
        *,
        run_id: UUID,
        run_directory: Path,
        normalization_version: str,
        records: tuple[BatchRecord, ...],
        source_cannot_links: frozenset[tuple[UUID, UUID]],
        company_cannot_links: frozenset[tuple[UUID, UUID]],
    ) -> None:
        pa = cast(_ArrowModule, importlib.import_module("pyarrow"))
        parquet = cast(_ParquetModule, importlib.import_module("pyarrow.parquet"))

        record_schema = pa.schema(
            [
                ("record_key", pa.string()),
                ("record_kind", pa.string()),
                ("source_record_id", pa.string()),
                ("company_id", pa.string()),
                ("current_company_id", pa.string()),
                ("residency_partition", pa.string()),
                ("security_classification", pa.string()),
                ("normalized_name", pa.string()),
                ("jurisdiction_code", pa.string()),
                ("registration_id", pa.string()),
                ("lei", pa.string()),
                ("bank_golden_key", pa.string()),
                ("domain", pa.string()),
                ("locality", pa.string()),
                ("postal_code", pa.string()),
            ]
        )
        for kind in ("source", "company"):
            partition_directory = run_directory / "records" / kind
            partition_directory.mkdir(parents=True, exist_ok=True)
            rows = [
                cls._record_artifact_row(record) for record in records if record.record_kind == kind
            ]
            parquet.write_table(
                pa.Table.from_pylist(rows, schema=record_schema),
                partition_directory / "part-00000.parquet",
            )

        constraint_directory = run_directory / "constraints"
        constraint_directory.mkdir(parents=True, exist_ok=True)
        parquet.write_table(
            pa.Table.from_pylist(
                [
                    {"source_record_id": str(source_id), "company_id": str(company_id)}
                    for source_id, company_id in sorted(
                        source_cannot_links, key=lambda item: (str(item[0]), str(item[1]))
                    )
                ],
                schema=pa.schema([("source_record_id", pa.string()), ("company_id", pa.string())]),
            ),
            constraint_directory / "source-company-cannot-links.parquet",
        )
        parquet.write_table(
            pa.Table.from_pylist(
                [
                    {
                        "lower_company_id": str(lower_id),
                        "higher_company_id": str(higher_id),
                    }
                    for lower_id, higher_id in sorted(
                        company_cannot_links, key=lambda item: (str(item[0]), str(item[1]))
                    )
                ],
                schema=pa.schema(
                    [("lower_company_id", pa.string()), ("higher_company_id", pa.string())]
                ),
            ),
            constraint_directory / "company-cannot-links.parquet",
        )
        manifest = {
            "batch_run_id": str(run_id),
            "snapshot_format": "parquet-v1",
            "normalization_version": normalization_version,
            "partitions": {
                "source_records": "records/source/part-00000.parquet",
                "company_records": "records/company/part-00000.parquet",
                "source_company_cannot_links": ("constraints/source-company-cannot-links.parquet"),
                "company_cannot_links": "constraints/company-cannot-links.parquet",
            },
            "counts": {
                "source_records": sum(record.record_kind == "source" for record in records),
                "company_records": sum(record.record_kind == "company" for record in records),
                "source_company_cannot_links": len(source_cannot_links),
                "company_cannot_links": len(company_cannot_links),
            },
        }
        (run_directory / "manifest.json").write_bytes(
            orjson.dumps(manifest, option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS)
        )

    @staticmethod
    def _record_artifact_row(record: BatchRecord) -> dict[str, str | None]:
        return {
            "record_key": record.record_key,
            "record_kind": record.record_kind,
            "source_record_id": str(record.source_record_id) if record.source_record_id else None,
            "company_id": str(record.company_id) if record.company_id else None,
            "current_company_id": (
                str(record.current_company_id) if record.current_company_id else None
            ),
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
    def _proposal_from_row(row: Row) -> BatchProposal:
        return BatchProposal(
            proposal_type=cast(ProposalType, row["proposal_type"]),
            source_record_id=cast(UUID | None, row["source_record_id"]),
            company_id=cast(UUID | None, row["company_id"]),
            proposed_state=cast(
                Mapping[str, object], PostgresBatchStore._freeze(row["proposed_state"])
            ),
            evidence=cast(Mapping[str, object], PostgresBatchStore._freeze(row["evidence"])),
            status="shadow",
        )

    @classmethod
    def _freeze(cls, value: object) -> object:
        if isinstance(value, dict):
            mapping = cast(dict[object, object], value)
            return MappingProxyType({str(key): cls._freeze(item) for key, item in mapping.items()})
        if isinstance(value, list):
            sequence = cast(list[object], value)
            return tuple(cls._freeze(item) for item in sequence)
        return value

    @classmethod
    def _jsonable(cls, value: object) -> object:
        if isinstance(value, Mapping):
            mapping = cast(Mapping[object, object], value)
            return {str(key): cls._jsonable(item) for key, item in mapping.items()}
        if isinstance(value, (tuple, list, frozenset)):
            sequence = cast(tuple[object, ...] | list[object] | frozenset[object], value)
            return [cls._jsonable(item) for item in sequence]
        if isinstance(value, UUID):
            return str(value)
        return value
