import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from opensearchpy import AsyncOpenSearch, NotFoundError

JsonObject = dict[str, Any]


class StaleProjectionWrite(RuntimeError):
    """Raised when an external entity version would regress an indexed document."""


@dataclass(frozen=True, slots=True)
class IndexedProjection:
    company_id: UUID
    entity_version: int
    projection_version: str
    content_hash: str
    document: Mapping[str, Any]
    physical_index: str


@dataclass(frozen=True, slots=True)
class AliasSwap:
    current_index: str
    previous_indexes: tuple[str, ...]


class OpenSearchProjectionIndex:
    """Owns physical indexes, guarded writes, verification reads, and alias changes."""

    def __init__(
        self,
        *,
        client: AsyncOpenSearch,
        alias: str,
        index_prefix: str,
        mapping_path: Path,
    ) -> None:
        self._client = client
        self._alias = alias
        self._index_prefix = index_prefix.rstrip("-")
        self._mapping_path = self._resolve_mapping_path(mapping_path)

    async def ensure_initial_index(self) -> str:
        targets = await self.alias_targets()
        if len(targets) == 1:
            return targets[0]
        if len(targets) > 1:
            raise RuntimeError(f"projection alias {self._alias!r} has multiple write targets")
        physical_index = await self.create_physical_index(suffix="initial")
        await self.swap_alias(physical_index)
        return physical_index

    async def create_physical_index(self, *, suffix: str | None = None) -> str:
        if suffix is None:
            suffix = datetime.now(UTC).strftime("%Y%m%d%H%M%S") + f"-{uuid4().hex[:8]}"
        safe_suffix = re.sub(r"[^a-z0-9_-]+", "-", suffix.casefold()).strip("-")
        if not safe_suffix:
            raise ValueError("physical index suffix must contain a letter or number")
        physical_index = f"{self._index_prefix}-{safe_suffix}"
        body = cast(JsonObject, json.loads(self._mapping_path.read_text(encoding="utf-8")))
        await self._client.indices.create(index=physical_index, body=body)
        return physical_index

    async def put(
        self,
        physical_index: str,
        *,
        company_id: UUID,
        entity_version: int,
        document: Mapping[str, Any],
        refresh: bool = True,
    ) -> None:
        if entity_version < 1:
            raise ValueError("entity version must be positive")
        response = cast(
            JsonObject,
            await self._client.update(
                index=physical_index,
                id=str(company_id),
                body={
                    "scripted_upsert": True,
                    "script": {
                        "lang": "painless",
                        "source": (
                            "if (ctx._source.entity_version <= params.entity_version) "
                            "{ ctx._source = params.document } else { ctx.op = 'none' }"
                        ),
                        "params": {
                            "entity_version": entity_version,
                            "document": dict(document),
                        },
                    },
                    "upsert": dict(document),
                },
                params={
                    "refresh": "wait_for" if refresh else "false",
                    "retry_on_conflict": 3,
                },
            ),
        )
        if response.get("result") == "noop":
            raise StaleProjectionWrite(
                f"entity version {entity_version} would regress {company_id}"
            )

    async def repair(
        self,
        physical_index: str,
        *,
        company_id: UUID,
        entity_version: int,
        document: Mapping[str, Any],
    ) -> None:
        await self.put(
            physical_index,
            company_id=company_id,
            entity_version=entity_version,
            document=document,
        )

    async def get(
        self, company_id: UUID, *, index: str | None = None
    ) -> IndexedProjection | None:
        selected_index = index or self._alias
        try:
            response = cast(
                JsonObject,
                await self._client.get(index=selected_index, id=str(company_id)),
            )
        except NotFoundError:
            return None
        source = cast(JsonObject, response["_source"])
        return IndexedProjection(
            company_id=company_id,
            entity_version=int(source["entity_version"]),
            projection_version=str(source["projection_version"]),
            content_hash=str(source["content_hash"]),
            document=source,
            physical_index=str(response["_index"]),
        )

    async def alias_targets(self) -> tuple[str, ...]:
        try:
            response = cast(
                JsonObject,
                await self._client.indices.get_alias(name=self._alias),
            )
        except NotFoundError:
            return ()
        return tuple(sorted(response))

    async def swap_alias(self, physical_index: str) -> AliasSwap:
        previous = await self.alias_targets()
        actions: list[JsonObject] = [
            {"remove": {"index": index_name, "alias": self._alias}} for index_name in previous
        ]
        actions.append(
            {
                "add": {
                    "index": physical_index,
                    "alias": self._alias,
                    "is_write_index": True,
                }
            }
        )
        await self._client.indices.update_aliases(body={"actions": actions})
        return AliasSwap(current_index=physical_index, previous_indexes=previous)

    async def list_physical_indexes(self) -> tuple[str, ...]:
        try:
            response = cast(
                JsonObject,
                await self._client.indices.get(
                    index=f"{self._index_prefix}-*",
                    params={"expand_wildcards": "all"},
                ),
            )
        except NotFoundError:
            return ()
        return tuple(sorted(response))

    async def mapping(self, physical_index: str) -> JsonObject:
        return cast(
            JsonObject,
            await self._client.indices.get_mapping(index=physical_index),
        )

    async def refresh(self, physical_index: str) -> None:
        await self._client.indices.refresh(index=physical_index)

    async def count(self, *, index: str | None = None) -> int:
        response = cast(
            JsonObject,
            await self._client.count(index=index or self._alias, body={"query": {"match_all": {}}}),
        )
        return int(response["count"])

    async def scan_metadata(self, *, index: str | None = None) -> tuple[IndexedProjection, ...]:
        selected_index = index or self._alias
        response = cast(
            JsonObject,
            await self._client.search(
                index=selected_index,
                body={
                    "size": 10_000,
                    "sort": [{"company_id": "asc"}],
                    "_source": [
                        "company_id",
                        "entity_version",
                        "projection_version",
                        "content_hash",
                    ],
                    "query": {"match_all": {}},
                },
            ),
        )
        hits = cast(list[JsonObject], cast(JsonObject, response["hits"])["hits"])
        if len(hits) == 10_000:
            raise RuntimeError("projection metadata scan exceeded the safe single-request limit")
        return tuple(
            IndexedProjection(
                company_id=UUID(str(cast(JsonObject, hit["_source"])["company_id"])),
                entity_version=int(cast(JsonObject, hit["_source"])["entity_version"]),
                projection_version=str(
                    cast(JsonObject, hit["_source"])["projection_version"]
                ),
                content_hash=str(cast(JsonObject, hit["_source"])["content_hash"]),
                document=cast(JsonObject, hit["_source"]),
                physical_index=str(hit["_index"]),
            )
            for hit in hits
        )

    @staticmethod
    def _resolve_mapping_path(mapping_path: Path) -> Path:
        if mapping_path.is_absolute():
            return mapping_path
        project_root = Path(__file__).resolve().parents[4]
        return project_root / mapping_path
