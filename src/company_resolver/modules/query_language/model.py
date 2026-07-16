from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class QuerySyntaxError(ValueError):
    pass


class QueryField(StrEnum):
    NAME = "name"
    ALIAS = "alias"
    REGISTRATION = "reg"
    LEI = "lei"
    DOMAIN = "domain"
    COUNTRY = "country"
    ADDRESS = "address"
    STATUS = "status"
    SOURCE = "source"
    RELATED_TYPE = "related_type"
    UPDATED_AFTER = "updated_after"


class MatchType(StrEnum):
    TEXT = "text"
    PHRASE = "phrase"
    EXACT = "exact"
    DATE = "date"


class QueryClass(StrEnum):
    CANONICAL_ID = "canonical_id"
    LEI = "lei"
    REGISTRATION = "registration"
    DOMAIN = "domain"
    FIELDED = "fielded"
    FREE_TEXT = "free_text"


@dataclass(frozen=True, slots=True)
class QueryClause:
    field: QueryField | None
    match_type: MatchType
    value: str
    negated: bool = False
    fuzzy_eligible: bool = False
    date_value: date | None = None


@dataclass(frozen=True, slots=True)
class QueryCapabilities:
    allowed_fields: frozenset[QueryField]
    max_query_length: int
    max_clauses: int
    max_fuzzy_clauses: int
    minimum_fuzzy_term_length: int
    max_results: int
    max_candidates: int

    @classmethod
    def default(cls) -> "QueryCapabilities":
        return cls(
            allowed_fields=frozenset(QueryField),
            max_query_length=512,
            max_clauses=16,
            max_fuzzy_clauses=2,
            minimum_fuzzy_term_length=5,
            max_results=50,
            max_candidates=100,
        )


@dataclass(frozen=True, slots=True)
class CompiledQuery:
    clauses: tuple[QueryClause, ...]
    classification: QueryClass
    normalized: str
