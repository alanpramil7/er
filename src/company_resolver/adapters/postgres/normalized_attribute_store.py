from collections.abc import Mapping
from datetime import datetime
from types import MappingProxyType
from typing import Any, cast
from uuid import UUID

from psycopg import Connection
from psycopg.errors import IntegrityError
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from company_resolver.domain.errors import InvariantViolation
from company_resolver.modules.normalization.model import (
    NormalizedAttribute,
    NormalizedCompanyRecord,
)

Row = dict[str, Any]


class PostgresNormalizedAttributeStore:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connect(self) -> Connection[Row]:
        return Connection[Row].connect(self._database_url, row_factory=dict_row)

    def persist(self, record: NormalizedCompanyRecord) -> int:
        inserted = 0
        try:
            with self._connect() as connection:
                for attribute in record.attributes:
                    if attribute.source_record_id != record.source_record_id:
                        raise InvariantViolation(
                            "normalized attribute belongs to a different source record"
                        )
                    existing = connection.execute(
                        """
                        SELECT raw_value_hash, normalized_value, verification_status,
                               parsing_status, warnings
                        FROM source_company_attribute
                        WHERE source_record_id = %s AND attribute_type = %s
                          AND source_field = %s AND normalization_version = %s
                        FOR UPDATE
                        """,
                        (
                            record.source_record_id,
                            attribute.attribute_type,
                            attribute.source_field,
                            attribute.normalization_version,
                        ),
                    ).fetchone()
                    normalized_json = self._thaw(attribute.normalized_value)
                    warnings_json = list(attribute.warnings)
                    if existing is not None:
                        same = (
                            bytes(existing["raw_value_hash"]) == attribute.raw_value_hash
                            and existing["normalized_value"] == normalized_json
                            and existing["verification_status"] == attribute.verification_status
                            and existing["parsing_status"] == attribute.parsing_status
                            and existing["warnings"] == warnings_json
                        )
                        if not same:
                            raise InvariantViolation(
                                "normalization version produced different output for the same field"
                            )
                        continue
                    connection.execute(
                        """
                        INSERT INTO source_company_attribute (
                            source_record_id, attribute_type, source_field,
                            raw_value_hash, raw_value_reference, normalized_value,
                            normalization_version, verification_status, parsing_status,
                            warnings, recorded_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            record.source_record_id,
                            attribute.attribute_type,
                            attribute.source_field,
                            attribute.raw_value_hash,
                            attribute.source_field,
                            Jsonb(normalized_json),
                            attribute.normalization_version,
                            attribute.verification_status,
                            attribute.parsing_status,
                            Jsonb(warnings_json),
                            attribute.observed_at,
                        ),
                    )
                    inserted += 1
                connection.execute(
                    """
                    UPDATE source_record_processing
                    SET processing_status = 'normalized', normalization_version = %s,
                        updated_at = %s
                    WHERE source_record_id = %s
                    """,
                    (
                        record.normalization_version,
                        max(
                            (item.observed_at for item in record.attributes),
                            default=datetime.now().astimezone(),
                        ),
                        record.source_record_id,
                    ),
                )
            return inserted
        except InvariantViolation:
            raise
        except IntegrityError as error:
            raise InvariantViolation(
                "normalized attribute persistence violated a source evidence invariant"
            ) from error

    def attributes_for(self, source_record_id: UUID) -> tuple[NormalizedAttribute, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT attribute_type, source_field, raw_value_hash, raw_value_reference,
                       normalized_value, normalization_version, verification_status,
                       parsing_status, warnings, recorded_at
                FROM source_company_attribute
                WHERE source_record_id = %s
                ORDER BY attribute_type, source_field
                """,
                (source_record_id,),
            ).fetchall()
        return tuple(
            NormalizedAttribute(
                source_record_id=source_record_id,
                attribute_type=cast(str, row["attribute_type"]),
                source_field=cast(str, row["source_field"]),
                raw_value=MappingProxyType(
                    {"reference": cast(str | None, row["raw_value_reference"])}
                ),
                raw_value_hash=bytes(row["raw_value_hash"]),
                normalized_value=cast(Mapping[str, object], self._freeze(row["normalized_value"])),
                normalization_version=cast(str, row["normalization_version"]),
                verification_status=cast(str, row["verification_status"]),
                parsing_status=cast(str, row["parsing_status"]),
                warnings=tuple(str(item) for item in cast(list[object], row["warnings"])),
                observed_at=cast(datetime, row["recorded_at"]),
            )
            for row in rows
        )

    @classmethod
    def _thaw(cls, value: object) -> object:
        if isinstance(value, Mapping):
            mapping = cast(Mapping[object, object], value)
            return {str(key): cls._thaw(item) for key, item in mapping.items()}
        if isinstance(value, tuple):
            sequence = cast(tuple[object, ...], value)
            return [cls._thaw(item) for item in sequence]
        return value

    @classmethod
    def _freeze(cls, value: object) -> object:
        if isinstance(value, dict):
            mapping = cast(dict[object, object], value)
            return MappingProxyType({str(key): cls._freeze(item) for key, item in mapping.items()})
        if isinstance(value, list):
            sequence = cast(list[object], value)
            return tuple(cls._freeze(item) for item in sequence)
        return value
