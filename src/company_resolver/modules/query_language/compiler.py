import re
from datetime import date
from urllib.parse import urlsplit
from uuid import UUID

from company_resolver.modules.query_language.model import (
    CompiledQuery,
    MatchType,
    QueryCapabilities,
    QueryClass,
    QueryClause,
    QueryField,
    QuerySyntaxError,
)

_LEI_PATTERN = re.compile(r"^[A-Z0-9]{18}[0-9]{2}$")
_DOMAIN_PATTERN = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
_FORBIDDEN_UNQUOTED = frozenset("*?()[]{}~/\\^")
_EXACT_FIELDS = frozenset(
    {
        QueryField.REGISTRATION,
        QueryField.LEI,
        QueryField.DOMAIN,
        QueryField.COUNTRY,
        QueryField.STATUS,
        QueryField.SOURCE,
        QueryField.RELATED_TYPE,
    }
)


class SafeQueryLanguage:
    """Compile the supported user language into a bounded, engine-neutral AST."""

    def compile(self, raw_query: str, capabilities: QueryCapabilities) -> CompiledQuery:
        query = raw_query.strip()
        if not query:
            raise QuerySyntaxError("query cannot be empty")
        if len(query) > capabilities.max_query_length:
            raise QuerySyntaxError("query is too long")

        tokens = self._tokenize(query)
        if len(tokens) > capabilities.max_clauses:
            raise QuerySyntaxError("query has too many clauses")

        compiled_clauses = tuple(self._compile_token(token, capabilities) for token in tokens)
        clauses: list[QueryClause] = []
        fuzzy_slots = capabilities.max_fuzzy_clauses
        for clause in compiled_clauses:
            fuzzy_eligible = clause.fuzzy_eligible and fuzzy_slots > 0
            if fuzzy_eligible:
                fuzzy_slots -= 1
            clauses.append(
                QueryClause(
                    field=clause.field,
                    match_type=clause.match_type,
                    value=clause.value,
                    negated=clause.negated,
                    fuzzy_eligible=fuzzy_eligible,
                    date_value=clause.date_value,
                )
            )
        bounded_clauses = tuple(clauses)

        return CompiledQuery(
            clauses=bounded_clauses,
            classification=self._classify(bounded_clauses),
            normalized=" ".join(self._canonical_clause(clause) for clause in bounded_clauses),
        )

    def _tokenize(self, query: str) -> tuple[tuple[str | None, str, bool, bool], ...]:
        tokens: list[tuple[str | None, str, bool, bool]] = []
        index = 0
        while index < len(query):
            while index < len(query) and query[index].isspace():
                index += 1
            if index >= len(query):
                break

            negated = query[index] == "-"
            if negated:
                index += 1
                if index >= len(query) or query[index].isspace():
                    raise QuerySyntaxError("negation must precede a clause")

            field_name: str | None = None
            field_start = index
            cursor = index
            while cursor < len(query) and not query[cursor].isspace() and query[cursor] != '"':
                if query[cursor] == ":":
                    field_name = query[field_start:cursor]
                    index = cursor + 1
                    break
                cursor += 1

            quoted = index < len(query) and query[index] == '"'
            if quoted:
                index += 1
                value_chars: list[str] = []
                while index < len(query):
                    character = query[index]
                    if character == '"':
                        index += 1
                        break
                    if character == "\\" and index + 1 < len(query) and query[index + 1] == '"':
                        value_chars.append('"')
                        index += 2
                        continue
                    value_chars.append(character)
                    index += 1
                else:
                    raise QuerySyntaxError("unterminated quoted phrase")
                if index < len(query) and not query[index].isspace():
                    raise QuerySyntaxError("quoted phrase must end at a clause boundary")
                value = "".join(value_chars)
            else:
                start = index
                while index < len(query) and not query[index].isspace():
                    index += 1
                value = query[start:index]

            if not value:
                raise QuerySyntaxError("query clause value cannot be empty")
            tokens.append((field_name, value, negated, quoted))
        return tuple(tokens)

    def _compile_token(
        self,
        token: tuple[str | None, str, bool, bool],
        capabilities: QueryCapabilities,
    ) -> QueryClause:
        field_name, raw_value, negated, quoted = token
        field: QueryField | None = None
        if field_name is not None:
            try:
                field = QueryField(field_name)
            except ValueError as error:
                raise QuerySyntaxError(f"field {field_name!r} is not supported") from error
            if field not in capabilities.allowed_fields:
                raise QuerySyntaxError(f"field {field.value!r} is not permitted")

        value = raw_value.strip()
        if (
            not quoted
            and field is not QueryField.DOMAIN
            and any(character in _FORBIDDEN_UNQUOTED for character in value)
        ):
            raise QuerySyntaxError("wildcards, regular expressions, and grouping are not supported")

        if field is QueryField.UPDATED_AFTER:
            try:
                parsed_date = date.fromisoformat(value)
            except ValueError as error:
                raise QuerySyntaxError("updated_after must use YYYY-MM-DD") from error
            return QueryClause(
                field=field,
                match_type=MatchType.DATE,
                value=value,
                negated=negated,
                date_value=parsed_date,
            )

        if field in _EXACT_FIELDS:
            normalized = self._normalize_exact(field, value)
            return QueryClause(
                field=field,
                match_type=MatchType.EXACT,
                value=normalized,
                negated=negated,
            )

        match_type = MatchType.PHRASE if quoted else MatchType.TEXT
        fuzzy_eligible = (
            not negated
            and match_type is MatchType.TEXT
            and len(re.sub(r"\W", "", value, flags=re.UNICODE))
            >= capabilities.minimum_fuzzy_term_length
        )
        return QueryClause(
            field=field,
            match_type=match_type,
            value=value if quoted else value.casefold(),
            negated=negated,
            fuzzy_eligible=fuzzy_eligible,
        )

    def _normalize_exact(self, field: QueryField | None, value: str) -> str:
        if field is QueryField.DOMAIN:
            candidate = value if "://" in value else f"//{value}"
            hostname = urlsplit(candidate).hostname
            if hostname is None:
                raise QuerySyntaxError("domain value is invalid")
            normalized = hostname.rstrip(".").encode("idna").decode("ascii").casefold()
            if _DOMAIN_PATTERN.fullmatch(normalized) is None:
                raise QuerySyntaxError("domain value is invalid")
            return normalized
        if field in {QueryField.LEI, QueryField.COUNTRY}:
            return value.upper()
        return value.casefold()

    def _classify(self, clauses: tuple[QueryClause, ...]) -> QueryClass:
        positive = tuple(clause for clause in clauses if not clause.negated)
        if len(positive) == 1 and len(clauses) == 1:
            clause = positive[0]
            if clause.field is QueryField.LEI or (
                clause.field is None and _LEI_PATTERN.fullmatch(clause.value.upper())
            ):
                return QueryClass.LEI
            if clause.field is QueryField.REGISTRATION:
                return QueryClass.REGISTRATION
            if clause.field is QueryField.DOMAIN:
                return QueryClass.DOMAIN
            if clause.field is None:
                try:
                    UUID(clause.value)
                except ValueError:
                    pass
                else:
                    return QueryClass.CANONICAL_ID
        if any(clause.field is not None for clause in clauses):
            return QueryClass.FIELDED
        return QueryClass.FREE_TEXT

    def _canonical_clause(self, clause: QueryClause) -> str:
        prefix = "-" if clause.negated else ""
        field = f"{clause.field.value}:" if clause.field is not None else ""
        value = f'"{clause.value}"' if clause.match_type is MatchType.PHRASE else clause.value
        return f"{prefix}{field}{value}"
