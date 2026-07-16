from datetime import datetime
from typing import Any, cast
from uuid import UUID

from opensearchpy import AsyncOpenSearch, ConnectionError, ConnectionTimeout, NotFoundError
from opensearchpy.exceptions import OpenSearchException

from company_resolver.modules.authorization import AuthorizedScope, Classification
from company_resolver.modules.query_language import (
    CompiledQuery,
    MatchType,
    QueryClass,
    QueryField,
    QuerySyntaxError,
)
from company_resolver.modules.search import (
    SearchCandidate,
    SearchTimedOut,
    SearchUnavailable,
)

JsonObject = dict[str, Any]
_UNSUPPORTED_FIELDS = frozenset({QueryField.SOURCE, QueryField.RELATED_TYPE})


class OpenSearchCandidateIndex:
    """Translate the safe AST into bounded OpenSearch candidate retrieval."""

    def __init__(
        self,
        *,
        client: AsyncOpenSearch,
        alias: str,
        timeout_ms: int = 1500,
        max_candidates: int = 100,
        fuzziness: int = 1,
        max_expansions: int = 20,
    ) -> None:
        if not alias:
            raise ValueError("OpenSearch alias is required")
        if timeout_ms < 1 or max_candidates < 1:
            raise ValueError("OpenSearch timeout and candidate cap must be positive")
        if fuzziness not in {0, 1, 2} or max_expansions < 1 or max_expansions > 50:
            raise ValueError("OpenSearch fuzzy bounds are invalid")
        self._client = client
        self._alias = alias
        self._timeout_ms = timeout_ms
        self._max_candidates = max_candidates
        self._fuzziness = fuzziness
        self._max_expansions = max_expansions

    async def ready(self) -> bool:
        try:
            return bool(await self._client.indices.exists_alias(name=self._alias))
        except OpenSearchException:
            return False

    async def search(
        self,
        query: CompiledQuery,
        scope: AuthorizedScope,
        *,
        limit: int,
    ) -> tuple[SearchCandidate, ...]:
        if limit < 1 or limit > self._max_candidates:
            raise ValueError("candidate limit exceeds the configured maximum")
        body = self._body(query, scope, limit)
        try:
            response = cast(
                JsonObject,
                await self._client.search(
                    index=self._alias,
                    body=body,
                    params={
                        "request_timeout": self._timeout_ms / 1000,
                        "allow_partial_search_results": "false",
                    },
                ),
            )
        except ConnectionTimeout as error:
            raise SearchTimedOut("company search timed out") from error
        except (ConnectionError, NotFoundError, OpenSearchException) as error:
            raise SearchUnavailable("company search index is unavailable") from error
        if bool(response.get("timed_out")):
            raise SearchTimedOut("company search timed out")
        hits = cast(list[JsonObject], cast(JsonObject, response["hits"])["hits"])
        return tuple(self._candidate(hit, query) for hit in hits)

    def _body(
        self,
        query: CompiledQuery,
        scope: AuthorizedScope,
        limit: int,
    ) -> JsonObject:
        if not scope.residency_partitions:
            raise ValueError("search requires an authorized residency partition")
        if any(clause.field in _UNSUPPORTED_FIELDS for clause in query.clauses):
            raise QuerySyntaxError("source and related_type cannot be searched securely")

        filters: list[JsonObject] = [
            {"terms": {"residency_partition": sorted(scope.residency_partitions)}},
            {
                "terms": {
                    "security_tags": [
                        value.name
                        for value in Classification
                        if value <= scope.classification_ceiling
                    ]
                }
            },
            {"term": {"retired": False}},
        ]
        must: list[JsonObject] = []
        must_not: list[JsonObject] = []
        exact_fields = {
            QueryClass.CANONICAL_ID: ("company_id", "company_id"),
            QueryClass.LEI: ("lei_values", "lei"),
            QueryClass.REGISTRATION: ("registration_values", "registration"),
            QueryClass.DOMAIN: ("domain_values", "domain"),
        }
        if query.classification in exact_fields and len(query.clauses) == 1:
            field, matched_name = exact_fields[query.classification]
            value = self._exact_value(query.classification, query.clauses[0].value)
            must.append(self._term(field, value, matched_name))
        else:
            for clause in query.clauses:
                translated = self._clause(
                    clause.field,
                    clause.match_type,
                    clause.value,
                    clause.fuzzy_eligible,
                )
                if clause.negated:
                    must_not.append(translated)
                elif clause.field in {
                    QueryField.COUNTRY,
                    QueryField.STATUS,
                    QueryField.UPDATED_AFTER,
                }:
                    filters.append(translated)
                else:
                    must.append(translated)
        return {
            "size": limit,
            "timeout": f"{self._timeout_ms}ms",
            "track_total_hits": False,
            "_source": [
                "company_id",
                "entity_version",
                "projection_version",
                "indexed_at",
            ],
            "sort": [{"_score": "desc"}, {"company_id": "asc"}],
            "query": {
                "bool": {
                    "filter": filters,
                    "must": must,
                    "must_not": must_not,
                }
            },
            "highlight": {
                "number_of_fragments": 0,
                "fields": {
                    "preferred_name.search": {},
                    "aliases_flat": {},
                    "names.value.search": {},
                    "native_names": {},
                    "transliterated_names": {},
                    "address_search": {},
                },
            },
        }

    def _clause(
        self,
        field: QueryField | None,
        match_type: MatchType,
        value: str,
        fuzzy: bool,
    ) -> JsonObject:
        if field is QueryField.REGISTRATION:
            return self._term("registration_values", value.casefold(), "registration")
        if field is QueryField.LEI:
            return self._term("lei_values", value.casefold(), "lei")
        if field is QueryField.DOMAIN:
            return self._term("domain_values", value.casefold(), "domain")
        if field is QueryField.COUNTRY:
            return self._term("countries", value.upper(), "country")
        if field is QueryField.STATUS:
            return self._term("status", value.casefold(), "status")
        if field is QueryField.UPDATED_AFTER:
            return {
                "range": {
                    "updated_at": {
                        "gte": value,
                        "_name": "updated_at",
                    }
                }
            }
        if field is QueryField.ADDRESS:
            return self._text_query(
                "address_search", value, match_type, "address", fuzzy=fuzzy
            )
        if field is QueryField.ALIAS:
            return self._name_query(value, match_type, fuzzy, preferred=False, aliases=True)
        if field is QueryField.NAME:
            return self._name_query(value, match_type, fuzzy, preferred=True, aliases=False)
        if field is None:
            return self._name_query(value, match_type, fuzzy, preferred=True, aliases=True)
        raise QuerySyntaxError(f"field {field.value!r} cannot be searched securely")

    def _name_query(
        self,
        value: str,
        match_type: MatchType,
        fuzzy: bool,
        *,
        preferred: bool,
        aliases: bool,
    ) -> JsonObject:
        should: list[JsonObject] = []
        if preferred:
            should.extend(
                [
                    self._term(
                        "preferred_name.exact",
                        value.casefold(),
                        "preferred_name_exact",
                        boost=24.0,
                    ),
                    self._text_query(
                        "preferred_name.search",
                        value,
                        match_type,
                        "preferred_name",
                        boost=12.0,
                    ),
                    self._text_query(
                        "names.value.search",
                        value,
                        match_type,
                        "preferred_name",
                        boost=6.0,
                    ),
                    self._text_query(
                        "preferred_name.prefix",
                        value,
                        MatchType.TEXT,
                        "prefix",
                        boost=5.0,
                    ),
                    self._text_query(
                        "preferred_name.trigram",
                        value,
                        MatchType.TEXT,
                        "trigram",
                    ),
                    self._text_query(
                        "native_names",
                        value,
                        match_type,
                        "native_name",
                        boost=4.0,
                    ),
                    self._text_query(
                        "transliterated_names",
                        value,
                        match_type,
                        "transliteration",
                        boost=4.0,
                    ),
                ]
            )
        if aliases:
            should.extend(
                [
                    self._term(
                        "aliases_flat.exact",
                        value.casefold(),
                        "alias_exact",
                        boost=10.0,
                    ),
                    self._text_query(
                        "aliases_flat",
                        value,
                        match_type,
                        "alias",
                        boost=8.0,
                    ),
                    self._text_query(
                        "aliases_flat.prefix",
                        value,
                        MatchType.TEXT,
                        "prefix",
                        boost=5.0,
                    ),
                    self._text_query(
                        "aliases_flat.trigram",
                        value,
                        MatchType.TEXT,
                        "trigram",
                    ),
                ]
            )
        if fuzzy and self._fuzziness > 0:
            fuzzy_fields: list[str] = []
            if preferred:
                fuzzy_fields.append("preferred_name.search^6")
                fuzzy_fields.append("names.value.search^3")
            if aliases:
                fuzzy_fields.append("aliases_flat^4")
            should.append(
                {
                    "multi_match": {
                        "query": value,
                        "fields": fuzzy_fields,
                        "type": "best_fields",
                        "fuzziness": self._fuzziness,
                        "max_expansions": self._max_expansions,
                        "prefix_length": 2,
                        "_name": "preferred_name" if preferred else "alias",
                    }
                }
            )
        return {"bool": {"should": should, "minimum_should_match": 1}}

    @staticmethod
    def _text_query(
        field: str,
        value: str,
        match_type: MatchType,
        matched_name: str,
        *,
        boost: float | None = None,
        fuzzy: bool = False,
    ) -> JsonObject:
        options: JsonObject = {"query": value, "_name": matched_name}
        if boost is not None:
            options["boost"] = boost
        if fuzzy:
            options["fuzziness"] = 1
        query_type = "match_phrase" if match_type is MatchType.PHRASE else "match"
        return {query_type: {field: options}}

    @staticmethod
    def _term(
        field: str,
        value: object,
        matched_name: str,
        *,
        boost: float | None = None,
    ) -> JsonObject:
        options: JsonObject = {"value": value, "_name": matched_name}
        if boost is not None:
            options["boost"] = boost
        return {"term": {field: options}}

    @staticmethod
    def _exact_value(query_class: QueryClass, value: str) -> str:
        if query_class is QueryClass.CANONICAL_ID:
            return value.casefold()
        return value.casefold()

    def _candidate(self, hit: JsonObject, query: CompiledQuery) -> SearchCandidate:
        source = cast(JsonObject, hit["_source"])
        named_matches = {
            str(value) for value in cast(list[object], hit.get("matched_queries", []))
        }
        highlight = cast(JsonObject, hit.get("highlight", {}))
        for field in highlight:
            matched_field = self._highlight_field(str(field))
            if matched_field is not None:
                named_matches.add(matched_field)
        matched = tuple(sorted(named_matches))
        if not matched:
            matched = {
                QueryClass.CANONICAL_ID: ("company_id",),
                QueryClass.LEI: ("lei",),
                QueryClass.REGISTRATION: ("registration",),
                QueryClass.DOMAIN: ("domain",),
            }.get(query.classification, ())
        return SearchCandidate(
            company_id=UUID(str(source["company_id"])),
            entity_version=int(source["entity_version"]),
            projection_version=str(source["projection_version"]),
            index_version=str(hit["_index"]),
            indexed_at=datetime.fromisoformat(str(source["indexed_at"]).replace("Z", "+00:00")),
            engine_score=float(hit.get("_score") or 0.0),
            matched_fields=matched,
        )

    @staticmethod
    def _highlight_field(field: str) -> str | None:
        if field.startswith("preferred_name") or field.startswith("names.value"):
            return "preferred_name"
        if field.startswith("aliases_flat"):
            return "alias"
        if field.startswith("transliterated_names"):
            return "transliteration"
        if field.startswith("native_names"):
            return "native_name"
        if field.startswith("address_search"):
            return "address"
        return None
