from datetime import date

import pytest

from company_resolver.modules.query_language import (
    MatchType,
    QueryCapabilities,
    QueryClass,
    QueryField,
    QuerySyntaxError,
    SafeQueryLanguage,
)


@pytest.fixture
def language() -> SafeQueryLanguage:
    return SafeQueryLanguage()


def test_compiles_phrase_filter_and_negative_clause(language: SafeQueryLanguage) -> None:
    compiled = language.compile(
        'name:"acme bank" country:GB -status:dissolved', QueryCapabilities.default()
    )

    assert compiled.classification is QueryClass.FIELDED
    actual = [
        (clause.field, clause.match_type, clause.value, clause.negated)
        for clause in compiled.clauses
    ]
    assert actual == [
        (QueryField.NAME, MatchType.PHRASE, "acme bank", False),
        (QueryField.COUNTRY, MatchType.EXACT, "GB", False),
        (QueryField.STATUS, MatchType.EXACT, "dissolved", True),
    ]


def test_routes_uuid_and_identifier_shapes(language: SafeQueryLanguage) -> None:
    capabilities = QueryCapabilities.default()

    canonical = language.compile("0190f4ad-54a0-7e31-baa2-3f9b606fd8c0", capabilities)
    lei = language.compile("lei:5493001KJTIIGC8Y1R12", capabilities)
    registration = language.compile("reg:01234567", capabilities)
    domain = language.compile("domain:https://acme.example/about", capabilities)

    assert canonical.classification is QueryClass.CANONICAL_ID
    assert lei.classification is QueryClass.LEI
    assert registration.classification is QueryClass.REGISTRATION
    assert domain.classification is QueryClass.DOMAIN


def test_validates_updated_after(language: SafeQueryLanguage) -> None:
    compiled = language.compile("updated_after:2026-07-16", QueryCapabilities.default())

    assert compiled.clauses[0].date_value == date(2026, 7, 16)


@pytest.mark.parametrize(
    "query",
    [
        "name:acme*",
        "name:(acme)",
        "name:/acme.*/",
        "unknown:value",
        'name:"unterminated',
    ],
)
def test_rejects_unsafe_or_unsupported_syntax(language: SafeQueryLanguage, query: str) -> None:
    with pytest.raises(QuerySyntaxError):
        language.compile(query, QueryCapabilities.default())


def test_enforces_field_and_clause_limits(language: SafeQueryLanguage) -> None:
    capabilities = QueryCapabilities(
        allowed_fields=frozenset({QueryField.NAME}),
        max_query_length=64,
        max_clauses=2,
        max_fuzzy_clauses=1,
        minimum_fuzzy_term_length=5,
        max_results=10,
        max_candidates=20,
    )

    with pytest.raises(QuerySyntaxError, match="not permitted"):
        language.compile("country:GB", capabilities)
    with pytest.raises(QuerySyntaxError, match="too many clauses"):
        language.compile("one two three", capabilities)


def test_open_search_syntax_is_never_preserved_as_an_operator(language: SafeQueryLanguage) -> None:
    compiled = language.compile('name:"title:admin OR *"', QueryCapabilities.default())

    assert compiled.clauses[0].value == "title:admin OR *"
    assert compiled.clauses[0].match_type is MatchType.PHRASE
