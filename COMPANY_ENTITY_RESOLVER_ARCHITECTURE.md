# Banking-Grade Company Entity Resolver and Gmail-Style Search

**Technical architecture and implementation report**  
**Date:** 2026-07-16  
**Target:** Private-cloud/on-premises banking deployment  
**Expected scale:** 10 million–500 million source and related records  
**Online target:** approximately 50–100 ms p95 for company search, subject to production-shaped benchmarking

---

## 1. Executive decision

Build the platform as three separate but connected planes:

1. **Search plane** — interprets a user query and retrieves/ranks likely companies.
2. **Entity-resolution plane** — decides which source records represent the same real-world company and assigns a stable canonical company ID.
3. **Relationship plane** — retrieves accounts, transactions, cases, documents, counterparties, people, ownership links, and other records related to the selected canonical company.

Do not execute full entity resolution in the synchronous search request. Entity resolution is an evidence-heavy data-management process. It should run during ingestion and reconciliation, publish versioned decisions, and produce a denormalized search projection. The online path should only perform bounded candidate retrieval, ranking, canonical lookup, and authorized relationship retrieval.

### Recommended reference stack

| Responsibility | Recommended component | Why |
|---|---|---|
| Canonical entities, mappings, decisions, provenance, overrides | **PostgreSQL** | Transactional integrity, exact indexes, rich constraints, temporal/versioned models, auditability, mature HA/backup tooling |
| Gmail-style company search | **Self-managed OpenSearch or Elasticsearch** | Fast fielded lexical retrieval, aliases, analyzers, fuzzy/prefix search, filters, highlighting, ranking, horizontal scale |
| Raw immutable evidence | **Bank-operated S3-compatible object storage** | Replayable source history, retention controls, encryption, lower-cost bulk storage |
| Event and change transport | **Apache Kafka-compatible internal event bus** | Durable ordered partitions, replay, backpressure, decoupled ingestion and projections |
| Batch/distributed matching | **Apache Spark + Splink**, with custom deterministic rules | Scalable blocking, feature comparison, probabilistic Fellegi–Sunter linkage, interpretable match evidence |
| Commercial resolver alternative | **Air-gapped Senzing evaluation** | Potentially faster time to value, but procurement must validate explainability, CMK integration, HA/DR, licensing, throughput, and audit controls |
| Cache | **Redis-compatible private cache, optional** | Short-lived query/result caching only; never authoritative |
| Multi-hop graph | **None in version one**; later evaluate Neo4j or JanusGraph | PostgreSQL adjacency tables are enough for one-hop related-record retrieval; add a graph only after measured traversal requirements justify it |

### Firm recommendation

For the first production release, use:

- PostgreSQL as the system of record.
- OpenSearch as the search engine if the bank prefers an open-source-first, internally operated stack; use Elasticsearch if enterprise support and licensed capabilities justify it.
- Kafka for durable change propagation.
- Object storage for immutable raw records.
- Spark + Splink for offline and partitioned entity resolution.
- A stateless application tier for query parsing, authorization, bounded reranking, explanations, and relationship retrieval.
- PostgreSQL relationship tables for one-hop lookups.

This combination minimizes architectural novelty while preserving low latency, security, explainability, and future scale.

---

## 2. Scope and assumptions

### Confirmed requirements

- A search for a company should return the canonical company and records related to it.
- Search should feel similar to Gmail keyword search.
- The system must understand exact names, aliases, abbreviations, misspellings, registration identifiers, domains, addresses, and transliterations.
- Expected corpus size is 10M–500M records.
- Search latency should be in the millisecond range, with an initial target near 50–100 ms p95.
- Deployment is bank private cloud or on-premises.
- Public SaaS search or public model dependencies are not acceptable.
- Private networking, bank-controlled encryption keys, auditability, data residency, speed, and security are mandatory.

### Important unconfirmed requirements

The following must become explicit before production sizing and threshold approval:

- Peak and steady-state queries per second.
- Number of concurrent users and machine clients.
- Number of canonical companies versus source/related records.
- Ingestion rate and acceptable index freshness.
- Countries, scripts, and languages.
- Required false-merge and false-split tolerances by use case.
- Which decisions may be automated and which require dual-control review.
- Required RPO/RTO, number of data centers, and residency partitions.
- Whether related-record searches include transaction text, documents, emails, or only structured records.
- Maximum relationship depth and fan-out.

Where these are unknown, this report gives safe defaults and requires benchmark gates rather than claiming guaranteed capacity.

---

## 3. Terminology: three problems that must not be conflated

### 3.1 Search

Search answers:

> “Given this query, which company entities are most relevant?”

It uses exact lookup, token search, prefix search, phrase search, filters, aliases, spelling tolerance, and ranking. Search scores are relevance values. They are not identity probabilities.

Example:

```text
name:"acme bank" country:GB -status:closed
```

The result may be a ranked list:

1. ACME Bank plc — UK
2. ACME Banking Services Ltd — UK
3. Acme Bank International SA — Luxembourg

### 3.2 Entity resolution

Entity resolution answers:

> “Do source records A and B refer to the same real-world legal or operational company?”

It uses identifiers, names, addresses, domains, jurisdictions, dates, source reliability, contradictions, probabilistic evidence, and human decisions.

Examples:

- `ACME BANK PLC`, company number `01234567`, and `Acme Bank Public Limited Company`, registration ID `01234567` are almost certainly the same entity.
- `Acme Holdings Ltd` and `Acme Bank plc` may be related but are not necessarily the same legal entity.
- Two records sharing `acme.com` may be a parent and subsidiary rather than the same entity.

### 3.3 Relationship retrieval

Relationship retrieval answers:

> “What records or entities are connected to canonical company C?”

Examples:

- Accounts owned by the company.
- Transactions involving it.
- Cases and alerts linked to it.
- Directors and beneficial owners.
- Parent/subsidiary relationships.
- Documents mentioning it.
- Other entities sharing an address, phone, director, or domain.

A stable `canonical_company_id` is the join key connecting all three planes.

---

## 4. Architecture principles

1. **Stable identity:** canonical company IDs are immutable. Company attributes and assignments are versioned.
2. **Evidence preservation:** raw values are never overwritten by normalization.
3. **Exact first:** authoritative identifiers outrank fuzzy names.
4. **Contradictions matter:** conflicting registration IDs or jurisdictions must reduce confidence or prohibit a merge.
5. **Bounded online work:** no unbounded fuzzy expansion, all-pairs matching, or deep graph traversal in the search request.
6. **Read projections:** the search index is a denormalized, rebuildable projection—not the source of truth.
7. **Explainability:** every automatic or manual match decision records the evidence, rules/model version, threshold, and actor.
8. **Version everything:** source schemas, normalization rules, aliases, matching features, model parameters, thresholds, entity clusters, and index mappings.
9. **Secure by default:** no direct user access to databases or search clusters; all access passes through policy-enforcing services.
10. **Benchmark before sizing:** product documentation provides starting guidance, not a guarantee for the bank’s workload.
11. **Prefer false splits over false merges where harm is asymmetric:** incorrectly combining different legal entities can contaminate KYC, AML, sanctions, exposure, and risk decisions.
12. **Reversibility:** merges, splits, and canonical attribute choices must be reversible without losing source history.

---

## 5. Logical reference architecture

```text
                           BANK USERS / INTERNAL SYSTEMS
                                      |
                             API Gateway / WAF
                                      |
                     Authentication + Authorization + Purpose
                                      |
                         Company Resolution API Tier
                    /                 |                  \
             Query parser       Search coordinator     Audit emitter
                  |                    |                  |
                  |             OpenSearch cluster      Durable audit bus
                  |                    |
                  |              canonical IDs
                  |                    |
                  +------------ bounded reranker
                                       |
                            PostgreSQL canonical store
                              /                    \
                     Company profile        Related-record indexes
                              |                    |
                              +------ response ----+

INGESTION AND RESOLUTION

Source systems -> Connectors -> Immutable raw zone -> Validation/schema registry
                                             |
                                      Normalization/enrichment
                                             |
                               Deterministic exact-key matching
                                  /                         \
                           confident                      ambiguous
                              |                               |
                         assignment                 blocking/candidates
                                                          |
                                               probabilistic scoring
                                                          |
                                                merge/review/reject
                                                          |
                                      Canonical company + source mappings
                                                          |
                                                Transactional outbox
                                                          |
                                          Kafka / durable change stream
                                          /                         \
                              Search projection builder      Relationship projector
                                          |                         |
                                  OpenSearch indexes          PostgreSQL/optional graph
```

### Deployment zones

Use separate network and administrative zones:

- **Ingress zone:** API gateway, rate limits, WAF, user/session validation.
- **Application zone:** stateless resolution/search services.
- **Data zone:** PostgreSQL, search cluster, Kafka, object storage.
- **Analytics zone:** Spark/Splink workers with controlled read/write paths.
- **Administration zone:** bastions/PAM, deployment controllers, backup services, KMS/HSM clients.
- **Security/monitoring zone:** SIEM, metrics, traces, immutable audit archive.

No component should require public internet access at runtime. Software updates should flow through approved internal mirrors and artifact promotion.

---

## 6. Data required

Entity resolution quality depends more on data quality, provenance, and labels than on the matching algorithm. A sophisticated model cannot recover identifiers or context that were never collected.

### 6.1 Core company attributes

Collect, where legally and operationally available:

- Legal name.
- Previous legal names.
- Trading names and brands.
- Native-script names.
- Transliteration variants.
- Abbreviations and acronyms.
- Legal form: Ltd, LLC, GmbH, SA, NV, plc, partnership, branch, etc.
- Incorporation jurisdiction and country.
- Registration authority.
- Company registration number.
- Tax/VAT/GST identifiers.
- LEI.
- BIC/SWIFT where relevant.
- Regulator or license identifiers.
- Incorporation, dissolution, and status dates.
- Active, inactive, dissolved, merged, acquired, or unknown status.
- Registered, operating, mailing, and historical addresses.
- Postal-code components and geographic coordinates where permitted.
- Verified web domains and historical domains.
- Phone numbers.
- Generic corporate email domains; avoid treating individual email addresses as company identity without policy approval.
- Industry codes: NACE, NAICS, SIC, internal sector taxonomy.
- Parent, subsidiary, branch, and ownership relationships.
- Directors, officers, authorized signatories, and beneficial owners where use is authorized.

### 6.2 Banking source records

Potential source systems include:

- Customer master and KYC systems.
- Core banking customer/account systems.
- Payments and counterparty masters.
- Trade-finance systems.
- CRM.
- AML cases and alerts.
- Sanctions-screening results.
- Credit-risk and exposure systems.
- Vendor/procurement systems.
- Merchant acquiring records.
- Corporate registry feeds.
- LEI/GLEIF data.
- Licensed business-information providers.
- Internal documents and correspondence, if approved for search.

Each source must have a documented authority level. A government registry identifier should usually carry more identity weight than an unverified free-text transaction counterparty name.

### 6.3 Provenance metadata

For every value, keep:

- Source system.
- Source record ID.
- Source field.
- Ingestion timestamp.
- Effective/valid-from and valid-to dates.
- Source extraction version.
- Data owner.
- Jurisdiction and residency classification.
- Confidentiality classification.
- Verification state.
- Reliability score or source tier.
- Raw payload reference.
- Transformation/normalization version.

### 6.4 Negative and contradictory evidence

Store disagreement explicitly:

- Conflicting authoritative registration IDs.
- Incompatible jurisdictions.
- Non-overlapping life-cycle dates.
- Different legal forms when legally significant.
- Explicit “not the same” steward decisions.
- Known parent/subsidiary rather than same-entity relationships.
- Shared service-provider address or domain.
- Reused phone numbers.

Without negative evidence, graph-style transitive clustering can over-merge entire groups of companies.

### 6.5 Ground-truth labels

Build an adjudicated dataset containing:

- Confirmed same-entity pairs.
- Confirmed different-entity pairs.
- Hard negatives with similar names.
- Parent/subsidiary pairs.
- Branch versus legal-entity cases.
- Merged/acquired/re-registered companies.
- Shared addresses, domains, directors, and phone numbers.
- Multilingual and multi-script names.
- Typographical errors and OCR corruption.
- Common legal suffixes.
- Sparse records.

Labels should include reviewer, reason, evidence, date, and adjudication version. Do not train and evaluate on labels generated only by the same model being tested.

---

## 7. Canonical data model

The authoritative model should preserve evidence and decisions. Do not reduce all information to one mutable `company` row.

### 7.1 Core entities

```text
canonical_company
company_name
company_identifier
company_address
company_domain
company_phone
source_record
source_company_attribute
match_decision
match_feature_evidence
company_relationship
related_record_link
entity_event
steward_review
```

### 7.2 Illustrative PostgreSQL schema

This is conceptual, not drop-in production DDL:

```sql
create table canonical_company (
    company_id uuid primary key,
    entity_version bigint not null,
    preferred_legal_name text not null,
    jurisdiction_code text,
    legal_form_code text,
    lifecycle_status text not null,
    incorporated_on date,
    dissolved_on date,
    survivorship_ruleset_version text not null,
    created_at timestamptz not null,
    updated_at timestamptz not null,
    valid_from timestamptz not null,
    valid_to timestamptz,
    security_classification text not null,
    residency_partition text not null
);

create table source_record (
    source_record_id uuid primary key,
    source_system text not null,
    source_native_key text not null,
    schema_version text not null,
    payload_hash bytea not null,
    raw_payload_uri text not null,
    source_event_time timestamptz,
    ingested_at timestamptz not null,
    residency_partition text not null,
    security_classification text not null,
    unique (source_system, source_native_key, payload_hash)
);

create table source_company_assignment (
    assignment_id uuid primary key,
    source_record_id uuid not null references source_record,
    company_id uuid not null references canonical_company,
    decision_id uuid not null,
    assignment_status text not null,
    valid_from timestamptz not null,
    valid_to timestamptz,
    entity_version bigint not null
);

create index source_company_assignment_company_idx
    on source_company_assignment (company_id, valid_to);

create table company_identifier (
    company_identifier_id uuid primary key,
    company_id uuid not null references canonical_company,
    identifier_type text not null,
    authority text,
    jurisdiction_code text,
    raw_value text not null,
    normalized_value text not null,
    check_status text,
    verification_status text not null,
    source_record_id uuid references source_record,
    valid_from timestamptz,
    valid_to timestamptz,
    unique nulls not distinct (
        identifier_type,
        authority,
        jurisdiction_code,
        normalized_value,
        company_id
    )
);

create index company_identifier_exact_idx
    on company_identifier (
        identifier_type,
        jurisdiction_code,
        normalized_value
    );

create table company_name (
    company_name_id uuid primary key,
    company_id uuid not null references canonical_company,
    name_type text not null,
    raw_name text not null,
    normalized_name text not null,
    compact_name text,
    token_sorted_name text,
    language_code text,
    script_code text,
    transliteration_method text,
    is_preferred boolean not null default false,
    source_record_id uuid references source_record,
    valid_from timestamptz,
    valid_to timestamptz
);

create table match_decision (
    decision_id uuid primary key,
    source_record_id uuid not null references source_record,
    candidate_company_id uuid references canonical_company,
    decision text not null,
    match_probability numeric(8,7),
    confidence_band text not null,
    decision_origin text not null,
    ruleset_version text not null,
    model_version text,
    threshold_version text not null,
    reviewer_id text,
    reason_code text not null,
    supersedes_decision_id uuid references match_decision,
    created_at timestamptz not null
);

create table match_feature_evidence (
    decision_id uuid not null references match_decision,
    feature_name text not null,
    source_value_hash bytea,
    candidate_value_hash bytea,
    comparison_level text not null,
    feature_value numeric,
    match_weight numeric,
    explanation text,
    primary key (decision_id, feature_name)
);

create table company_relationship (
    relationship_id uuid primary key,
    from_company_id uuid not null references canonical_company,
    to_company_id uuid not null references canonical_company,
    relationship_type text not null,
    ownership_percentage numeric,
    valid_from date,
    valid_to date,
    source_record_id uuid references source_record,
    confidence_band text not null,
    security_classification text not null
);

create index relationship_from_idx
    on company_relationship (from_company_id, relationship_type, valid_to);

create index relationship_to_idx
    on company_relationship (to_company_id, relationship_type, valid_to);
```

### 7.3 Versioning approach

Use immutable event/decision history and current-state projections:

- `company_id` never changes.
- `entity_version` increases when the canonical profile or cluster membership changes.
- Old assignments remain queryable using validity intervals.
- Merge and split operations create events and new versions rather than deleting history.
- Search documents carry `company_id`, `entity_version`, `projection_version`, and `indexed_at`.
- API clients may request or cache a specific entity version.

### 7.4 Survivorship

Survivorship chooses the displayed canonical value; it does not erase alternatives.

Example policy:

1. Current authoritative registry value.
2. Verified KYC value.
3. Verified LEI/business-data provider.
4. Most recent high-quality internal source.
5. Most frequent value only as a final fallback.

Make rules jurisdiction- and attribute-specific. The best legal name source may differ from the best operating address source.

---

## 8. Search document design

Create one compact, denormalized search document per canonical company. Keep large related records in separate indexes/tables.

### 8.1 Example document

```json
{
  "company_id": "018fa7b9-...",
  "entity_version": 184,
  "projection_version": "company-search-v7",
  "preferred_name": "ACME Bank plc",
  "preferred_name_normalized": "acme bank",
  "names": [
    {
      "value": "ACME Bank plc",
      "normalized": "acme bank",
      "type": "legal",
      "language": "en",
      "script": "Latn"
    },
    {
      "value": "Acme Banking",
      "normalized": "acme banking",
      "type": "trading"
    }
  ],
  "aliases_flat": ["acme bank", "acme banking", "abp"],
  "identifiers": [
    {
      "type": "company_number",
      "jurisdiction": "GB",
      "value": "01234567",
      "verified": true
    },
    {
      "type": "lei",
      "value": "549300...",
      "verified": true
    }
  ],
  "domains": ["acmebank.example"],
  "countries": ["GB"],
  "cities": ["london"],
  "postal_codes": ["ec2..."],
  "address_search": ["1 example street london ec2"],
  "legal_form": "PLC",
  "status": "active",
  "industry_codes": ["6419"],
  "source_tier_max": 1,
  "relationship_counts": {
    "accounts": 14,
    "transactions": 125000,
    "documents": 84,
    "subsidiaries": 7
  },
  "security_tags": ["INTERNAL"],
  "residency_partition": "UK",
  "updated_at": "2026-07-16T10:15:30Z",
  "indexed_at": "2026-07-16T10:15:32Z"
}
```

### 8.2 Index-field strategy

Use multiple representations rather than one destructively normalized field:

- Exact keyword: identifiers, domains, canonical IDs, country, status.
- Standard text: legal and trading names.
- Prefix/search-as-you-type field: interactive typing.
- Character n-grams: controlled spelling tolerance and partial names.
- Token-shingle field: phrase-like matching.
- Script-preserving field: native name search.
- Transliteration field: cross-script discovery.
- Address components: country, region, city, postal code, street tokens.
- Optional phonetic field: only after language-specific evaluation.

Avoid unconstrained n-grams over every large text field; they increase index size and query cost.

### 8.3 Company and related-record indexes

Use separate indexes:

- `company-search-vN` — one document per canonical company.
- `company-related-record-vN-*` — documents, cases, accounts, counterparties, or transaction summaries, partitioned by type and residency.

The first request finds companies. A second bounded request retrieves related records by `company_id`. This prevents a company-name query from scanning hundreds of millions of unrelated transaction documents.

---

## 9. Normalization pipeline

Normalization should create additional derived fields. Never replace raw evidence.

### 9.1 General Unicode normalization

Recommended derived sequence:

1. Validate encoding and reject/flag malformed byte sequences.
2. Preserve raw text exactly.
3. Apply Unicode normalization to a derived field—usually NFKC where compatibility folding is useful, after jurisdiction/language testing.
4. Apply locale-aware case folding.
5. Standardize whitespace.
6. Standardize selected punctuation variants.
7. Create a diacritic-preserving form.
8. Optionally create a diacritic-folded search form.
9. Detect language/script where reliable.
10. Generate transliterations as separate fields.

NFKC can change compatibility characters. It must be versioned and tested; it should never be the only retained representation.

### 9.2 Company-name normalization

For each name generate:

- Raw name.
- Unicode/case-normalized name.
- Punctuation-normalized name.
- Compact form without spaces for selected comparisons.
- Token list.
- Token-sorted form.
- Legal-suffix-aware form.
- Abbreviation-expanded/contracted variants.
- Character n-grams.
- Native-script and transliterated forms.

#### Legal suffix handling

Do not globally remove words such as `bank`, `group`, `holdings`, `international`, or `services`; they may distinguish entities.

Maintain a jurisdiction-specific legal-form dictionary:

```text
GB: limited, ltd, public limited company, plc, llp
DE: gmbh, ag, kg, gbr
FR: sa, sas, sarl
US: inc, incorporated, corporation, corp, llc, lp
```

Generate a suffix-stripped comparison field but retain the original normalized name. Give suffix agreement/disagreement its own feature rather than treating it as irrelevant.

### 9.3 Identifier normalization

Each identifier type needs a dedicated parser:

- Remove only permitted formatting characters.
- Normalize case.
- Validate expected length and pattern.
- Apply check-digit validation where defined.
- Bind the value to authority and jurisdiction.
- Preserve leading zeros when meaningful.
- Track verification status and source.

Never compare registration numbers across jurisdictions without authority context. `12345678` in one registry is not the same identifier as `12345678` in another.

### 9.4 Domain normalization

- Lowercase host names.
- Convert internationalized domain names consistently while preserving original form.
- Remove URL scheme, path, query, and fragment.
- Normalize trailing dots.
- Identify registrable domain using an internally maintained public-suffix dataset.
- Track subdomain separately.
- Distinguish verified corporate domains from free-email providers, hosting providers, accountants, and corporate-service providers.

A shared domain is strong evidence only when it is verified and known to identify one legal entity. Large groups often share a domain.

### 9.5 Address normalization

Parse into structured fields:

- Country.
- Region/state/province.
- City/locality.
- Postal code.
- Street name.
- House/building number.
- Unit/suite.
- Building/landmark.
- PO box.

Use country-specific postal normalization and address libraries inside the bank boundary. Retain:

- Raw address.
- Parsed address.
- Normalized formatted address.
- Geocode or coarse geospatial cell where permitted.
- Address type and validity interval.

Shared registered-agent or office-service addresses must be downweighted.

### 9.6 Transliteration

Use ICU/CLDR transforms to generate search variants, but:

- Preserve original script.
- Store transliteration method and version.
- Do not assume reversibility.
- Do not use transliteration alone as an identity key.
- Test per script and jurisdiction.
- Support multiple variants when conventions differ.

Examples such as Arabic, Cyrillic, Greek, Han, Japanese, and Korean names need script-specific evaluation. A single “ASCII fold everything” strategy is not safe.

---

## 10. Entity-resolution algorithm

Use a staged pipeline.

### 10.1 Stage A: deterministic high-precision resolution

Apply exact, versioned rules first.

Possible automatic matches:

- Same verified registration ID, authority, and jurisdiction.
- Same valid LEI, subject to lifecycle and data-quality checks.
- Explicit crosswalk supplied by an authoritative system.
- Same bank-assigned golden customer/company ID.

Possible strong but non-conclusive evidence:

- Same verified corporate domain.
- Same normalized legal name + postal code + country.
- Same name + address + phone.

Possible prohibitions:

- Conflicting verified registration IDs from the same authority.
- Explicit steward “not same” decision.
- Incompatible legal lifecycles.
- Known parent/subsidiary relationship.

Rules must produce evidence records, not just a boolean.

### 10.2 Stage B: blocking/candidate generation

Comparing every record with every entity is infeasible. At 500M records, all-pairs comparison is approximately `1.25 × 10^17` unordered pairs.

Run multiple blocking passes and union candidates:

1. Exact registration ID + authority.
2. Exact LEI or verified identifier.
3. Verified domain.
4. Normalized name prefix + country.
5. Name character n-gram key + country.
6. Token-sorted name hash + jurisdiction.
7. Transliteration key + country.
8. Name + postal-code prefix.
9. Name + city.
10. Address locality + uncommon name token.
11. Phonetic key only for supported language groups.
12. Historical alias key.

Blocking should maximize **candidate recall** while limiting candidate count. If a true match never reaches scoring, the model cannot recover it.

Track per-block:

- Candidate recall on the gold set.
- Mean and p95 candidates per record.
- Worst-case blocks.
- Skew by common name, country, and script.
- Compute time and shuffle volume.

Avoid blocks based only on common terms such as `bank`, `trading`, `international`, or a major city.

### 10.3 Stage C: feature comparison

Candidate-pair features can include:

#### Identifier features

- Exact authoritative identifier match.
- Identifier format/check-digit validity.
- Conflicting identifier.
- Shared identifier authority.

#### Name features

- Exact normalized-name match.
- Jaro-Winkler or edit similarity.
- Trigram similarity.
- Token Jaccard/containment.
- Rare-token agreement.
- Token-order agreement.
- Legal-suffix agreement.
- Acronym/abbreviation match.
- Alias match.
- Native/transliterated match.
- Common-name frequency adjustment.

#### Address features

- Exact postal code.
- Country/region/city agreement.
- Street and number similarity.
- Geospatial distance where permitted.
- Shared-service-address penalty.

#### Domain/contact features

- Verified registrable-domain match.
- Shared group-domain flag.
- Phone match after country normalization.
- Generic/free-email penalty.

#### Context features

- Jurisdiction compatibility.
- Legal-form compatibility.
- Lifecycle overlap.
- Parent/subsidiary evidence.
- Source reliability.
- Record recency.

### 10.4 Probabilistic scoring

Fellegi–Sunter is a strong explainable baseline. For each comparison level `l` of feature `j`:

```text
m_j(l) = P(comparison level l | records are a match)
u_j(l) = P(comparison level l | records are not a match)
weight_j(l) = log(m_j(l) / u_j(l))
```

Total evidence:

```text
W = prior_log_odds + Σ weight_j(level_j)
P(match | evidence) = 1 / (1 + exp(-W))
```

Rare agreements should carry more information than common agreements. Matching on an unusual full legal name is more useful than matching on `Global Trading Ltd`.

Use term-frequency adjustments where supported. Version all `m`, `u`, prior, feature, and threshold parameters.

### 10.5 Supervised models

After sufficient adjudicated labels exist, compare the probabilistic baseline with:

- Logistic regression.
- Gradient-boosted trees.
- Pairwise neural/text models for difficult names.
- Learned-to-rank models for online relevance.

Keep exact rules and contradiction constraints outside the learned model. In banking, a slightly more accurate opaque model may be worse than an interpretable model if it cannot be governed, reproduced, or challenged.

LLMs should not be on the first-line identity-decision path. They may later assist stewards by summarizing evidence inside an approved private environment, but their output should not silently merge entities.

### 10.6 Decision thresholds

Use at least three bands:

```text
score >= T_auto_merge     -> automatic assignment/merge
T_review <= score < T_auto_merge -> human review
score < T_review          -> reject/no match/new entity
```

Thresholds should vary by use case and evidence pattern. Example:

- KYC legal-entity consolidation: extremely high auto-merge precision.
- Search suggestion: lower threshold is acceptable because results are candidates, not identity decisions.
- AML investigation: show ambiguous candidates, but clearly label uncertainty.

Never use the online search score as the automatic-merge score.

### 10.7 Clustering

Pairwise matches must be converted into entity clusters carefully.

Naive connected components can over-merge:

```text
A resembles B
B resembles C
therefore A, B, C are merged
```

The conclusion may be wrong if A and C have contradictory identifiers.

Use constrained clustering:

- Hard cannot-link constraints.
- Cluster-level identifier uniqueness rules.
- Jurisdiction/legal-form checks.
- Cluster coherence scoring.
- Maximum cluster growth alarms.
- Re-evaluation when a new edge joins two large clusters.
- Human review for high-impact merges.

### 10.8 Merge, split, and override operations

Administrative operations need:

- Optimistic concurrency using entity version.
- Idempotency keys.
- Before/after preview.
- Full evidence display.
- Reason code and free-text justification.
- Dual authorization for sensitive merges/splits.
- Effective time.
- Downstream impact estimate.
- Reversible event.
- Re-index/re-projection job.
- Audit record.

A manual decision should not be silently overwritten by a later model run. It should be represented as a pinned constraint until reviewed or expired.

---

## 11. Online Gmail-style search

### 11.1 Query language

Start with a deliberately small grammar:

```text
free words
"exact phrase"
-field:value or -word
name:value
alias:value
reg:value
lei:value
domain:value
country:value
address:value
status:value
source:value
related_type:value
updated_after:YYYY-MM-DD
```

Later add parentheses and explicit `AND`/`OR` only if users need them.

Examples:

```text
acme bank
"acme bank" country:GB
reg:01234567
lei:549300...
domain:acme.example
name:acme address:london -status:dissolved
alias:"international business machines"
```

### 11.2 Parsing

Parse into an abstract syntax tree, not a raw OpenSearch query string. This prevents query injection and lets the service enforce limits.

```json
{
  "must": [
    {"field": "name", "type": "phrase", "value": "acme bank"},
    {"field": "country", "type": "exact", "value": "GB"}
  ],
  "must_not": [
    {"field": "status", "type": "exact", "value": "dissolved"}
  ]
}
```

Enforce:

- Maximum query length.
- Maximum clauses.
- Maximum fuzzy clauses.
- Maximum prefix expansion.
- Allowed fields per caller.
- Allowed date ranges.
- Maximum result window.
- Timeouts.

### 11.3 Query classification and routing

Before lexical search, classify query shape:

- UUID/canonical ID.
- LEI.
- Registration number.
- Domain/URL.
- Email-like value.
- Phone.
- Free-text company name.
- Fielded expression.

Routing examples:

- Canonical ID -> PostgreSQL exact lookup or exact search field.
- Verified identifier -> exact index first.
- Domain -> exact domain candidates, then lexical fallback.
- Name -> lexical retrieval.
- Mixed query -> filtered lexical retrieval.

### 11.4 Two-stage online retrieval

#### Stage 1: retrieve candidates

Search a bounded candidate set, commonly 50–500 companies depending on query class.

Use:

- Exact keyword matches.
- BM25 on preferred/legal names.
- Alias fields.
- Prefix fields.
- Controlled fuzzy matching.
- Character n-gram fields.
- Address and country filters.
- Transliteration fields.

#### Stage 2: rerank

Rerank only the bounded set using application or search-engine features.

Illustrative formula:

```text
rank_score =
    12.0 * exact_verified_identifier
  + 8.0  * exact_preferred_name
  + 6.0  * exact_alias
  + 5.0  * verified_domain_match
  + 3.0  * lexical_name_score_normalized
  + 2.5  * trigram_similarity
  + 2.0  * country_compatibility
  + 1.5  * address_locality_match
  + 1.0  * active_status
  + 0.5  * source_quality
  - 8.0  * conflicting_identifier
  - 4.0  * incompatible_jurisdiction
  - 2.0  * shared_service_provider_evidence
```

This is an example, not a production model. Fit and evaluate weights using representative queries and relevance judgments.

### 11.5 Returned scores

Return separate concepts:

- `search_score`: relevance for this user query.
- `resolution_confidence`: confidence in the source-to-canonical assignments already made.
- `confidence_band`: exact/strong/probable/ambiguous, or another governed vocabulary.
- `matched_fields`: why the result appeared.
- `entity_version` and `index_version`.

Do not return `92% same company` merely because a fuzzy name score was high.

### 11.6 Related-record retrieval

After the user selects or the API resolves a canonical company:

```text
GET company profile by company_id
GET related records WHERE company_id = ? AND authorized_scope
```

Use indexed `company_id` adjacency. Fetch summaries first and details lazily. Avoid N+1 calls for each record type; batch or parallelize bounded requests.

Recommended first response:

- Canonical company summary.
- Top matched aliases/identifiers.
- Counts by related-record type.
- A small first page of the most relevant records.
- Cursors for additional pages.

---

## 12. Database and search technology analysis

### 12.1 PostgreSQL

**Use for:**

- Canonical company state.
- Source-to-company mappings.
- Match decisions and evidence.
- Version history.
- Steward operations.
- Exact identifier lookups.
- One-hop relationships.
- Transactional outbox.

**Strengths:**

- ACID transactions and constraints.
- Mature security, backup, PITR, replication, and auditing ecosystem.
- B-tree indexes for exact identifiers.
- `pg_trgm` GiST/GIN indexes for moderate fuzzy lookup and operational fallback.
- Flexible relational joins and temporal models.

**Limitations:**

- It should not be the only Gmail-style search engine at 100M–500M heterogeneous searchable records.
- Large fuzzy/disjunctive text queries and highlighting are better handled by a dedicated search engine.
- Horizontal write scaling is more involved than in distributed search/storage systems.

**Decision:** mandatory authoritative store.

### 12.2 OpenSearch

**Use for:** primary self-managed search projection.

**Strengths:**

- Fielded full-text search.
- Exact filters and aggregations.
- Fuzzy, prefix, phrase, n-gram, and multilingual analyzers.
- Security integration options including TLS, LDAP/AD-oriented environments, roles, and audit features.
- OpenSearch Benchmark for production-shaped workload testing.

**Limitations:**

- Operationally demanding at scale.
- Search indexes are eventually consistent projections.
- Mapping, shard, and query design strongly affect performance.
- Security plug-in configuration must be tested rather than assumed.

**Decision:** recommended default when bank-operated open-source-first search is preferred.

### 12.3 Elasticsearch

**Use for:** same search-plane role as OpenSearch.

**Strengths:**

- Mature search and relevance capabilities.
- Strong operational documentation and tooling.
- Entity-centric projections and rank-evaluation support.
- Enterprise support options.

**Limitations:**

- Licensing/procurement considerations.
- Must still be operated and secured inside the bank boundary.
- Product features do not remove the need for application-owned identity decisions and projection correctness.

**Decision:** equally valid if approved licensing and support outweigh OpenSearch preference.

### 12.4 Vespa

**Use for:** alternative when sophisticated custom ranking and independent scaling of stateless query containers are central.

**Strengths:**

- Strong multi-stage ranking architecture.
- Stateless container tier scales independently from content nodes.
- Useful for hybrid lexical/vector/custom ranking workloads.

**Limitations:**

- Smaller internal skills pool in many banks.
- Higher learning curve.
- Operational and schema model differs from Elasticsearch/OpenSearch.

**Decision:** shortlist for benchmark if custom ranking becomes the dominant requirement; not the simplest MVP default.

### 12.5 SolrCloud

**Use for:** alternative when the bank already has mature Solr expertise and operations.

**Strengths:**

- Mature Lucene-based search.
- Sharding, replicas, leader election, and ZooKeeper-based coordination.
- Strong fielded search capabilities.

**Limitations:**

- Additional ZooKeeper operational dependency.
- Less likely to be the default if no existing Solr platform/team exists.

**Decision:** viable incumbent choice, not recommended for a greenfield team without Solr experience.

### 12.6 Redis

**Use for:** short-lived cache, rate limiting, and perhaps query-session state.

Do not store canonical identity or irreversible decisions only in Redis. Cache keys must include authorization scope, residency, query version, and index/entity version where relevant.

### 12.7 Cassandra/ScyllaDB

Potentially useful for extremely high-volume key-based related-record adjacency, but not needed initially if PostgreSQL partitioned tables meet latency and throughput. Adding it early creates another consistency and operational boundary.

### 12.8 Graph databases

Do not add a graph database merely because the domain contains relationships.

PostgreSQL is sufficient for:

- Company -> accounts.
- Company -> cases.
- Company -> documents.
- Company -> immediate owners/subsidiaries.
- Reverse lookups indexed by endpoint.

Evaluate graph technology only for workloads such as:

- Variable-depth beneficial ownership.
- Fraud-ring traversal.
- Shared director/address/domain networks.
- Shortest/path explanation queries.
- Pattern matching over many edge types.

**Neo4j:** easier graph development and mature query language, but understand per-database scaling, clustering, and composite-database transaction constraints.

**JanusGraph:** suited to very large distributed graph backends, but introduces storage/index backend choices and more operational complexity.

### 12.9 Entity-resolution tools

#### Spark + Splink

Recommended open implementation baseline:

- Distributed execution through Spark.
- Probabilistic record linkage based on Fellegi–Sunter.
- Blocking, parameter estimation, match weights, and interpretable evidence.
- Custom rules and cluster constraints around it.

Do not treat a documented scale claim as proof of 500M performance. Benchmark the bank’s skew, fields, candidate blocks, and hardware.

#### Senzing

A credible commercial candidate if the bank wants a packaged resolver. Air-gapped runtime compatibility is useful but not enough. Procurement must validate:

- Data model fit for legal companies.
- Explainability and evidence export.
- Deterministic overrides and cannot-link constraints.
- Database dependencies.
- Horizontal scale and throughput.
- HA/DR.
- CMK/HSM integration.
- Audit completeness.
- Offline upgrade process.
- Licensing and support.
- Benchmark results on representative data.

---

## 13. Ingestion and projection pipeline

### 13.1 End-to-end sequence

1. Extract source event/batch.
2. Assign immutable source identity.
3. Validate source schema and required metadata.
4. Store immutable raw payload.
5. Generate normalized and parsed attributes.
6. Validate identifiers/check digits.
7. Apply deterministic exact-match rules.
8. If unresolved, generate candidates through multiple blocks.
9. Calculate comparison features.
10. Score pair candidates.
11. Apply contradiction and cannot-link rules.
12. Assign automatically, queue for review, or create a new entity.
13. Update canonical entity and version in PostgreSQL.
14. Write an outbox event in the same transaction.
15. Publish to Kafka.
16. Build/update company search projection.
17. Update relationship adjacency.
18. Reconcile PostgreSQL version against index version.
19. Emit operational and audit events.

### 13.2 Idempotency

Exactly-once effects are achieved through idempotent design, not wishful assumptions:

- Source event key = source system + native key + source version/hash.
- Deduplicate ingestion events.
- Use unique constraints.
- Use idempotency keys for administrative commands.
- Carry monotonically increasing entity versions.
- Projection consumers ignore stale versions.
- Store consumer offsets/checkpoints.
- Support replay from raw data and event logs.

### 13.3 Transactional outbox

Canonical changes and the event announcing them must commit atomically:

```text
BEGIN
  update canonical tables
  insert entity_event/outbox row
COMMIT
```

A publisher then sends the outbox row to Kafka and marks/purges it according to retention policy. The search index is updated asynchronously.

### 13.4 Reconciliation

Run continuous and scheduled checks:

- Canonical entity version versus search document version.
- Missing documents.
- Duplicate canonical IDs in projection.
- Orphaned relationship links.
- Outbox age.
- Consumer lag.
- Raw-to-normalized record count.
- Assignment count and status distribution.
- Hash comparison for projection payloads.

Search transforms can be useful for secondary summaries but should not be the only correctness mechanism for deletes, lifecycle changes, and resolution decisions.

### 13.5 Full re-resolution

Rules and evidence improve. Support:

- Partitioned reprocessing by jurisdiction/source/date.
- Shadow clusters that do not affect production.
- Diff reports for proposed merges/splits.
- Risk scoring for changed assignments.
- Steward sampling.
- Canary release.
- Rapid rollback to prior model/ruleset.

---

## 14. Performance and capacity engineering

### 14.1 Latency budget

An example p95 budget for a company-first search:

| Stage | Budget |
|---|---:|
| Gateway, authentication context, rate limit | 5–10 ms |
| Query parse/classification/policy | 2–5 ms |
| OpenSearch exact/lexical retrieval | 20–40 ms |
| Bounded reranking | 5–15 ms |
| Canonical/summary lookup | 5–15 ms |
| Small related-record summary lookup | 5–15 ms |
| Serialization/network margin | 5–10 ms |
| **Total** | **47–110 ms** |

The budget is illustrative. If authentication depends on a slow remote policy service or the query fans out across many shards, 50 ms will not be met.

A practical SLO may separate endpoints:

- Company search only: p95 <= 75 ms.
- Search + company summary: p95 <= 100 ms.
- Search + first related-record page: p95 <= 150 ms.
- Deep relationship traversal: asynchronous or separate, looser SLO.

### 14.2 Bounded work controls

Enforce hard limits:

- Top candidates retrieved.
- Results returned.
- Fuzzy expansions.
- Boolean clauses.
- Prefix length.
- Highlighted fields.
- Aggregation cardinality.
- Relationship page size.
- Graph depth and fan-out.
- Request timeout.
- Per-user and per-service QPS.

### 14.3 Sharding

Use vendor guidance only as a starting point. Elastic documentation suggests shard sizes around 10–50 GB and below 200M documents per shard as general guidance, while emphasizing workload-specific benchmarking.

Recommended partition order:

1. Mandatory legal/residency boundary.
2. Tenant/business boundary only when queries are normally scoped to it.
3. Capacity-based index/shard partitioning.

Avoid partitioning by first letter or semantic category if typical queries must search all partitions; that creates broad fan-out.

### 14.4 Sizing model

Measure:

```text
primary_index_bytes = canonical_documents × measured_bytes_per_indexed_document
replicated_bytes = primary_index_bytes × (1 + replica_count)
required_disk = replicated_bytes / target_disk_utilization
```

Add snapshot and reindex headroom separately.

Example only:

```text
50M canonical companies
measured average primary-index footprint: 4 KB/company
primary index: ~200 GB
1 replica: ~400 GB
65% target disk utilization: ~615 GB minimum data-node capacity
plus merge/reindex/snapshot/OS headroom
```

Actual footprint can be far higher with n-grams, nested fields, stored source, term vectors, many aliases, and address text. Benchmark with final mappings.

At 500M related records, do not place every full related payload in the company index. Store compact searchable projections, keep large raw payloads elsewhere, and partition indexes by record type/time/residency.

### 14.5 Memory and storage

- Use fast NVMe for search data nodes.
- Size page cache and JVM/native memory according to product guidance.
- Keep heap from consuming all RAM; filesystem cache is important for Lucene-based engines.
- Keep hot company index and current aliases on high-performance nodes.
- Move historical related records to warm tiers only if latency SLOs permit.
- Avoid network-attached storage with unpredictable latency unless benchmarked and supported.

### 14.6 Caching

Cache only where hit rates justify complexity:

- Exact canonical-ID/profile lookup.
- Very common public/internal company searches.
- Query parsing plans.
- Authorization-independent dictionaries.

Cache key must include:

- Normalized query.
- Caller authorization/purpose scope or a safe visibility partition.
- Residency partition.
- Search index version.
- Relevant filters.

Never leak a result from a more privileged scope through a shared cache.

### 14.7 Benchmark plan

Use OpenSearch Benchmark/Rally-equivalent tooling plus application-level load tests.

Dataset dimensions:

- 10M, 50M, 100M, and target upper-bound records.
- Real alias counts and name lengths.
- Real country/script distribution.
- Real identifier/address sparsity.
- Real common-name skew.
- Production security and TLS enabled.
- Concurrent indexing and entity updates.

Query mix:

- Exact ID.
- Exact domain.
- Exact name.
- Prefix typing.
- Misspelled name.
- Alias.
- Cross-script/transliterated name.
- Name + country/address filters.
- Negative clauses.
- Zero-result query.
- Pathological but permitted query.
- Related-record pagination.

Test conditions:

- Warm and cold cache.
- Normal load.
- 2x expected peak.
- Node loss.
- Replica recovery.
- Concurrent reindex.
- Kafka/CDC lag.
- Search snapshot.
- Database failover.

Acceptance requires p50/p95/p99, throughput, error rate, saturation, index freshness, and correctness—not only average latency.

---

## 15. Security architecture

### 15.1 Threat model

Protect against:

- Unauthorized employee/company-data lookup.
- Bulk enumeration and scraping.
- Cross-tenant/residency leakage.
- Search-query injection.
- Privilege escalation through search filters.
- Cache-based data leakage.
- Tampering with match decisions.
- Malicious or accidental mass merge/split.
- Poisoned source feeds.
- Compromised service accounts.
- Search cluster compromise.
- Backup/snapshot exfiltration.
- Audit-log tampering.
- Software supply-chain compromise.
- Denial from expensive queries, without implementing destructive or uncontrolled behavior.

### 15.2 Identity and access

- Integrate users with bank IAM using OIDC/SAML at the gateway as appropriate.
- Use workload identities and mTLS for service-to-service calls.
- Do not use shared long-lived database credentials.
- Enforce RBAC plus ABAC/purpose controls.
- Pass a signed authorization context, not user-supplied role headers.
- Use separate roles for search users, investigators, data stewards, operators, security auditors, and break-glass administrators.
- Apply least privilege at application, database, search index, object storage, and queue layers.

### 15.3 Authorization model

Policy inputs may include:

- User/service identity.
- Role.
- Business purpose.
- Case/engagement ID.
- Legal entity/region.
- Residency partition.
- Data classification.
- Record type.
- Investigation assignment.
- Time-bound approval.

The service should inject mandatory filters. A caller must not be able to remove them through query syntax.

### 15.4 Encryption and key management

- TLS 1.2+ or bank-required profile for all network paths; prefer TLS 1.3 where approved.
- mTLS between sensitive services.
- Encrypt PostgreSQL storage, WAL, replicas, backups, and exported dumps.
- Encrypt search data, snapshots, and inter-node transport.
- Encrypt Kafka traffic, broker storage, and backup.
- Encrypt raw object storage with bank-managed keys.
- Manage keys through internal KMS/HSM.
- Separate key administrators from database/search operators.
- Rotate keys and test recovery after rotation.
- Maintain crypto inventory and certificate-expiry monitoring.

### 15.5 Audit

Audit at least:

- Actor and workload identity.
- Session/correlation/trace ID.
- Purpose or case ID.
- Timestamp and source network context.
- Governed query representation or protected hash.
- Mandatory authorization filters.
- Canonical IDs returned/accessed.
- Source/related records opened.
- Response count and status.
- Entity/index/model/ruleset versions.
- Administrative command and before/after state.
- Match evidence shown to reviewer.
- Reviewer decision and reason.
- Export/download actions.
- Break-glass usage.

Do not put unrestricted raw sensitive values in general application logs. Send security audit events to a durable, access-controlled, tamper-evident/WORM-capable archive and SIEM.

### 15.6 Data minimization

- The company search index should contain only fields needed for search and display.
- Keep highly sensitive KYC/transaction details in their source or protected related-record store.
- Return summaries and opaque IDs before full details.
- Apply field masking/tokenization.
- Use retention schedules and legal holds.
- Document lawful purpose and jurisdictional requirements with bank legal/compliance teams.

### 15.7 Query abuse controls

- Rate-limit by user, service, and purpose.
- Detect broad enumeration patterns.
- Block leading-wildcard and unbounded-regex queries unless explicitly required and isolated.
- Cap fuzzy distance and expansions.
- Cap export size.
- Require asynchronous approved jobs for bulk extraction.
- Alert on unusual zero-filter searches, large pagination, or repeated alphabetical scans.

### 15.8 Supply-chain controls

- No runtime public package/image downloads.
- Internal signed artifact repositories.
- SBOMs for services and third-party products.
- Vulnerability scanning and patch SLAs.
- Signature/provenance verification.
- Approved base images.
- Reproducible build process where possible.
- Restricted build-to-production promotion.
- Offline update procedure and rollback test.

### 15.9 Regulatory alignment

Map controls to applicable regimes. Depending on location and use, this can include:

- DORA for EU financial entities: ICT risk management, continuity, backup, restoration testing, incident management, and third-party risk.
- GDPR/data-protection requirements for personal data in related records.
- NIST SP 800-53 as a control catalog and NIST SP 800-57 for key management.
- Local banking regulator and outsourcing/cloud guidance.
- Internal model-risk management if probabilistic or learned decisions affect regulated processes.

This architecture report is technical guidance, not legal advice. The bank’s compliance and legal teams must determine applicability.

---

## 16. High availability and disaster recovery

### 16.1 Per-plane strategy

#### PostgreSQL

- Multi-node HA across independent fault domains.
- Synchronous replication within the primary site if required for near-zero data loss.
- PITR with encrypted WAL archive.
- Separate DR site or tested restore path.
- Automated failover only with split-brain protections.
- Regular restore verification.

#### Search cluster

- Replica for each critical shard.
- Nodes spread across fault domains.
- Dedicated cluster-manager/master-eligible nodes according to product design.
- Encrypted snapshots to separate storage/security boundary.
- Ability to rebuild from canonical store and events.
- Capacity headroom for node loss and shard relocation.

#### Kafka/event bus

- Replicated partitions.
- Quorum/controller resilience.
- Producer acknowledgments and idempotence settings appropriate to durability needs.
- Monitored retention sufficient for consumer recovery/replay.

#### Object storage

- Versioning/immutability where required.
- Cross-site replication or backup.
- Lifecycle and legal-hold controls.
- Recovery test for raw evidence and model artifacts.

#### Resolution jobs

- Checkpointed jobs.
- Idempotent output.
- Restartable partitions.
- Model/ruleset artifact backup.

### 16.2 Suggested service targets

Final values require business approval. An example:

| Plane | RPO | RTO | Notes |
|---|---:|---:|---|
| Canonical PostgreSQL, primary-site failure | near 0–1 min | 15–30 min | Depends on synchronous topology |
| Search index | 5–15 min | 30–60 min | Rebuildable, but snapshots reduce recovery time |
| Raw evidence | near 0 | 1–4 h | Must preserve legal/audit evidence |
| Relationship projection | 5–15 min | 1 h | Rebuildable from canonical/events |
| Offline resolution jobs | checkpoint interval | 4–24 h | Not usually on synchronous search path |
| Audit trail | near 0 | 1 h | Durable event buffering required |

### 16.3 Degraded modes

Design explicit behavior:

- Search unavailable, PostgreSQL available: exact identifier and limited trigram fallback for privileged/critical use.
- PostgreSQL read replica unavailable: search can return limited summary but mark profile/relationship data unavailable.
- Projection lag high: return freshness timestamp and block decisions requiring current data.
- Audit sink unavailable: buffer durably; fail closed for highly sensitive administration if buffer limits are reached.
- Graph unavailable: return one-hop relationship data only.

### 16.4 Exercises

Test at least:

- Search data node failure.
- Cluster-manager failure.
- PostgreSQL primary failure.
- Network partition.
- Lost/corrupt index.
- Kafka broker failure.
- Stalled projection consumer.
- Site outage.
- Snapshot corruption.
- KMS/HSM unavailability.
- Credential/certificate rotation.
- Full raw-data replay.

Record measured RPO/RTO, not only designed values.

---

## 17. APIs

### 17.1 Resolve/search

```http
POST /v1/companies:resolve
Content-Type: application/json
Idempotency-Key: optional-for-machine-workflow
```

```json
{
  "query": "name:\"acme bank\" country:GB",
  "limit": 20,
  "include": ["summary", "matched_fields", "relationship_counts"],
  "as_of": "2026-07-16T00:00:00Z",
  "purpose": {
    "code": "AML_INVESTIGATION",
    "case_id": "CASE-12345"
  }
}
```

Response:

```json
{
  "query_id": "q_01...",
  "trace_id": "tr_01...",
  "index_version": "company-search-v7",
  "index_freshness": "2026-07-16T10:15:32Z",
  "results": [
    {
      "company_id": "018fa7b9-...",
      "entity_version": 184,
      "preferred_name": "ACME Bank plc",
      "jurisdiction": "GB",
      "status": "active",
      "search_score": 18.74,
      "resolution_confidence": {
        "band": "strong",
        "minimum_assignment_probability": 0.998
      },
      "matched_fields": [
        {"field": "preferred_name", "reason": "exact normalized phrase"},
        {"field": "country", "reason": "exact filter"}
      ],
      "relationship_counts": {
        "accounts": 14,
        "cases": 3,
        "documents": 84
      }
    }
  ],
  "next_cursor": null
}
```

### 17.2 Canonical profile

```http
GET /v1/companies/{company_id}?version=current
```

Return authorized canonical attributes, provenance summaries, and freshness.

### 17.3 Source records

```http
GET /v1/companies/{company_id}/records?type=kyc&limit=50&cursor=...
```

### 17.4 Relationships

```http
GET /v1/companies/{company_id}/relationships
    ?type=SUBSIDIARY,OWNER
    &direction=both
    &valid_at=2026-07-16
    &depth=1
    &limit=100
    &cursor=...
```

Version one should enforce `depth=1`. Higher depth should be a separate controlled endpoint/job after graph requirements are approved.

### 17.5 Steward operations

```http
POST /v1/steward/reviews/{review_id}:decide
POST /v1/steward/companies:merge
POST /v1/steward/companies/{company_id}:split
POST /v1/steward/assignments/{assignment_id}:pin
GET  /v1/steward/companies/{company_id}/decision-history
```

Require optimistic version, idempotency key, reason, evidence acknowledgment, and second approver where policy requires.

### 17.6 API behavior

- Use cursor pagination, not deep offset pagination.
- Return stable machine-readable reason codes.
- Include correlation/trace ID.
- Include freshness and entity/index versions.
- Enforce server-side timeouts.
- Make retries safe where possible.
- Use `429` for rate limits and `503` for temporary dependency unavailability.
- Do not reveal existence of unauthorized records through error differences.

---

## 18. Observability and SLOs

### 18.1 Search metrics

- Request count and error rate.
- p50/p95/p99 by query class.
- Exact versus lexical/fuzzy routing.
- Candidate count.
- Shard fan-out.
- Search and rerank time.
- Timeout and partial-result rate.
- Zero-result rate.
- Ambiguous-result rate.
- Cache hit ratio.
- Query rejection by safety limit.
- Index refresh/freshness.

### 18.2 Resolution metrics

- Records ingested.
- Exact-match rate.
- Candidate-generation recall on sampled labels.
- Candidates per record.
- Auto-merge/review/reject rate.
- Match score distribution.
- False merge/split reports.
- Cluster size distribution.
- Large-cluster growth.
- Steward queue age and throughput.
- Override and reversal rate.
- Drift by source, country, language, and script.

### 18.3 Pipeline metrics

- Source lag.
- Validation failures.
- Raw-store write failures.
- Kafka lag.
- Outbox age.
- Projection failures/retries.
- PostgreSQL/index version divergence.
- Reconciliation mismatch count.
- Dead-letter queue depth.
- Reprocessing progress.

### 18.4 Infrastructure metrics

- CPU, memory, heap/GC, filesystem cache indicators.
- Disk latency, utilization, merge pressure.
- Search thread/queue saturation.
- PostgreSQL locks, replication lag, WAL, connection pools.
- Kafka under-replicated partitions and consumer lag.
- Network latency and TLS errors.
- KMS/HSM latency and errors.

### 18.5 Correctness alerts

Correctness alarms are as important as CPU alarms:

- Sudden increase in automatic merges.
- Sudden decrease in new-entity creation.
- Cluster exceeding expected size.
- Conflicting verified identifiers in one cluster.
- Search document older than canonical version.
- Projection divergence above threshold.
- Manual overrides unexpectedly replaced.
- Country/script-specific match-rate shift.

### 18.6 Tracing

Trace:

```text
gateway -> authz -> parser -> search -> reranker -> PostgreSQL -> related store -> audit
```

Do not attach raw sensitive query values to broadly accessible traces. Use protected IDs/hashes and controlled debug sampling.

---

## 19. Evaluation methodology

### 19.1 Entity-resolution metrics

Measure:

- Candidate/blocking recall.
- Pairwise precision, recall, and F1.
- False-merge rate.
- False-split rate.
- Precision at auto-merge threshold.
- Review-band precision and yield.
- Cluster metrics such as B-cubed precision/recall or pairwise cluster metrics.
- Probability calibration by score band.
- Performance by country, source, language, script, and data completeness.
- Steward decisions per 1,000 records.

False-merge and false-split costs are asymmetric. Set acceptance criteria by business process.

Illustrative—not universal—targets for a high-risk legal-entity auto-merge path might require:

- Auto-merge precision >= 99.9% on adjudicated, production-representative data.
- Candidate recall >= 99% for in-scope match types.
- All conflicting-authoritative-ID cases blocked from automatic merge.
- Review workload within approved staffing capacity.

The bank must choose actual targets.

### 19.2 Search metrics

- Recall@k.
- Precision@k.
- Mean reciprocal rank.
- NDCG@k.
- Exact-identifier success rate.
- Alias success rate.
- Typo success rate.
- Cross-script success rate.
- Zero-result rate.
- Time to first useful result.
- p50/p95/p99 latency.

Build a representative query judgment set. Search-engine rank-evaluation APIs can calculate metrics, but the bank must supply trustworthy representative queries and relevance judgments.

### 19.3 Security tests

- Authorization filter bypass attempts.
- Query parser injection.
- Cross-residency access.
- Cache leakage.
- Bulk enumeration.
- Privilege escalation.
- Audit completeness.
- Secret rotation.
- Backup access.
- TLS/certificate failure.
- Supply-chain and image-policy enforcement.
- Administrative dual-control enforcement.

### 19.4 Resilience tests

Run load while failing nodes and dependencies. A healthy steady-state benchmark alone is insufficient.

### 19.5 Release gates

Every ruleset/model/index release should include:

- Reproducible artifact and configuration.
- Offline comparison against current production.
- Breakdown by jurisdiction/script/source.
- Proposed merge/split diff.
- Security and performance test.
- Shadow deployment.
- Canary traffic.
- Automatic rollback criteria.
- Steward and model-risk approval where applicable.

---

## 20. Phased implementation roadmap

### Phase 0 — discovery, governance, and benchmark foundation

**Duration:** approximately 4–8 weeks, depending on data access.

Deliver:

- Source-system inventory.
- Data contracts and authority tiers.
- Jurisdiction/language/script inventory.
- Threat model and regulatory mapping.
- Canonical identity definition.
- Merge/split governance.
- Gold-label process.
- Search query corpus.
- SLO/RPO/RTO proposal.
- Production-shaped benchmark dataset.
- Technology proof-of-concept plan.

Exit criteria:

- Business agrees what “same company” means.
- High-risk cases such as branch, subsidiary, and merger are defined.
- Initial labels and expected query mix exist.

### Phase 1 — exact and lexical MVP

**Goal:** safe company-first search without advanced automatic fuzzy merges.

Deliver:

- PostgreSQL canonical model.
- Raw source archive.
- Normalization pipeline.
- Exact identifier matching.
- Names, aliases, domains, addresses.
- OpenSearch/Elasticsearch company index.
- Basic Gmail-style grammar.
- One-hop related-record retrieval.
- Audit, IAM, TLS, CMK, and observability baseline.
- Steward review UI/API for ambiguous records.

Scale test around 10M records first.

Exit criteria:

- Exact ID and known aliases work reliably.
- p95 target met for agreed query mix.
- All decisions and accesses are auditable.
- Index can be rebuilt from canonical data.

### Phase 2 — probabilistic resolution

Deliver:

- Multi-pass blocking.
- Feature store/evidence generation.
- Spark + Splink baseline.
- Auto/review/reject thresholds.
- Constrained clustering.
- Merge/split workflow.
- Transliteration support for priority scripts.
- Incremental and periodic reconciliation.
- Model/ruleset registry and release process.

Exit criteria:

- False-merge/false-split targets met on representative gold data.
- Review workload is acceptable.
- Decisions are explainable and reversible.

### Phase 3 — scale, HA, and DR hardening

Deliver:

- 100M–500M scale tests as needed.
- Final shard/partition topology.
- Peak-QPS and concurrent-indexing tests.
- Node/site failure exercises.
- DR restore and raw replay.
- Security penetration and abuse testing.
- Operational runbooks and on-call dashboards.
- Capacity model and growth thresholds.

Exit criteria:

- Performance and correctness SLOs met under failure conditions.
- Measured RPO/RTO accepted.
- Security and operational readiness approved.

### Phase 4 — advanced ranking and graph, only if justified

Possible additions:

- Learned reranker.
- Query feedback with governance and bias controls.
- Deep ownership paths.
- Fraud-ring exploration.
- Graph database.
- Private steward-assistance models.
- Cross-modal document evidence.

Do not start this phase because the technologies are attractive. Start it only after measured user requirements show that the simpler architecture is insufficient.

---

## 21. Team and operating model

A production system normally needs:

- Product owner/business analyst for investigation workflows.
- Data architect/domain modeler.
- Data engineers.
- Search/relevance engineer.
- Entity-resolution/data-science engineer.
- Backend/API engineers.
- Platform/SRE engineers.
- Security architect/engineer.
- Data governance and privacy representatives.
- Compliance/model-risk representatives.
- Data stewards/adjudicators.
- QA/performance engineers.

Entity resolution is not only a data-science project. Operations, governance, search relevance, and stewardship are first-class product capabilities.

---

## 22. Common failure modes

### 22.1 Treating fuzzy search as identity truth

A high lexical score means “similar text,” not “same legal entity.” Keep search and resolution scores separate.

### 22.2 Destructive normalization

Removing punctuation, suffixes, diacritics, and script information can collapse distinct entities. Preserve raw and multiple derived forms.

### 22.3 Treating transliteration as reversible

Transliteration is often lossy and ambiguous. Use it for candidate discovery, not sole identity proof.

### 22.4 All-pairs matching

It is computationally infeasible at large scale. Use multiple high-recall blocking passes.

### 22.5 Weak transitive clustering

Connected-components clustering can create giant incorrect clusters. Apply cannot-link constraints and cluster coherence checks.

### 22.6 Domain overconfidence

Parents, subsidiaries, brands, and service providers may share domains. Track verification and group context.

### 22.7 Losing source lineage

A “golden row” without provenance cannot be explained, corrected, or legally defended.

### 22.8 Non-versioned rules and models

If a past decision cannot be reproduced, audits, incident analysis, and rollback become unreliable.

### 22.9 Search index as source of truth

Indexes are optimized projections and may lag or be rebuilt. Canonical state and decisions belong in transactional storage.

### 22.10 Synchronous N+1 relationship retrieval

Fetching each related type or record one by one destroys latency. Use counts, batched queries, bounded parallelism, and pagination.

### 22.11 Uncontrolled fuzzy queries

Large edit distances, short terms, wildcard prefixes, and unlimited Boolean clauses can create severe load. Parse and bound them.

### 22.12 Silent projection lag

A healthy API can return stale identity data. Expose freshness and alert on version divergence.

### 22.13 Adding a graph database too early

Relationships alone do not justify a graph store. One-hop indexed tables are simpler and often faster for initial requirements.

### 22.14 Benchmarking synthetic uniform data only

Real names are skewed, aliases vary, and common blocks can explode. Use production-shaped distributions and security controls.

### 22.15 Ignoring stewardship capacity

A model that sends 20% of records to review may be unusable even if its aggregate accuracy is high.

### 22.16 Overloading one confidence number

Identity confidence, source reliability, search relevance, relationship confidence, and data freshness are different dimensions.

---

## 23. Concrete MVP blueprint

### Services

1. `source-ingestion-service`
2. `normalization-service`
3. `exact-resolution-service`
4. `candidate-resolution-job` using Spark/Splink
5. `canonical-company-service`
6. `company-search-service`
7. `relationship-service`
8. `stewardship-service`
9. `projection-service`
10. `audit-event-service`

Do not necessarily deploy ten independent microservices on day one. They are logical boundaries. A modular monolith plus separate batch/projection workers may be operationally superior initially.

### Initial physical deployment

- Three or more PostgreSQL nodes/roles according to bank-approved HA design.
- Three dedicated search cluster-manager nodes plus enough data nodes for benchmarked capacity.
- Kafka cluster across fault domains.
- S3-compatible object store.
- Kubernetes or VM deployment according to existing bank standards.
- Spark execution environment in analytics zone.
- Internal IAM, PKI, KMS/HSM, SIEM, artifact registry, secrets manager, and monitoring.

### Initial supported matching

- Canonical ID.
- Registration ID + authority + jurisdiction.
- LEI.
- Exact legal name.
- Alias/trading name.
- Verified domain.
- Name typo tolerance.
- Name + country.
- Name + address locality.
- Priority-script transliteration.

### Initial unsupported/deferred behavior

- Automatic merges based only on fuzzy names.
- Unbounded graph traversal.
- General semantic/vector search over all bank documents.
- LLM-based identity decisions.
- Fully autonomous parent/subsidiary inference.
- Unlimited wildcard/regex queries.

---

## 24. Proof-of-concept acceptance checklist

### Data

- [ ] At least two high-value source systems connected.
- [ ] Raw and normalized values retained.
- [ ] Authority and provenance captured.
- [ ] Representative multilingual and hard-negative cases included.
- [ ] Initial gold set independently adjudicated.

### Resolution

- [ ] Exact identifiers have deterministic behavior.
- [ ] Candidate recall measured.
- [ ] Feature evidence visible.
- [ ] Auto/review/reject thresholds defined.
- [ ] Cannot-link constraints tested.
- [ ] Merge/split is reversible.

### Search

- [ ] Exact, phrase, alias, typo, domain, identifier, and filtered queries work.
- [ ] Search and identity confidence are separate.
- [ ] Query grammar is parsed safely.
- [ ] Candidate/result/fuzzy limits enforced.
- [ ] Ranking quality measured on judged queries.

### Performance

- [ ] p50/p95/p99 measured.
- [ ] Peak concurrency tested.
- [ ] Concurrent ingestion tested.
- [ ] Node-failure latency tested.
- [ ] Index sizing measured, not estimated only.
- [ ] Relationship retrieval separately benchmarked.

### Security

- [ ] Private networking/default-deny egress.
- [ ] mTLS/service identity.
- [ ] Bank-managed encryption keys.
- [ ] RBAC/ABAC/purpose checks.
- [ ] No unauthorized cache sharing.
- [ ] Query and administrative audit.
- [ ] Bulk enumeration controls.
- [ ] Backup/snapshot protection.
- [ ] SBOM and offline update process.

### Operations

- [ ] Projection reconciliation.
- [ ] Backup restore.
- [ ] Raw-data replay.
- [ ] Failover runbooks.
- [ ] Correctness alerts.
- [ ] Capacity/growth alarms.
- [ ] Model/index rollback.

---

## 25. Decisions still required from the bank

Before final production design, obtain explicit answers to:

1. What legal/business definition of “same company” applies to each use case?
2. Are branches separate entities, operational units, or aliases?
3. How are parent, subsidiary, brand, and acquired-company relationships represented?
4. What false-merge rate is tolerable for KYC, AML, credit, and general search?
5. Which identifiers are authoritative in each jurisdiction?
6. Which countries, scripts, and languages are in scope for release one?
7. What are peak QPS, concurrency, and ingestion rates?
8. What search-index staleness is acceptable?
9. What RPO/RTO is mandatory?
10. How many sites/fault domains are available?
11. Can Elasticsearch licensing be approved, or is OpenSearch preferred?
12. Does the bank already operate Kafka, Spark, PostgreSQL, or Solr/OpenSearch platforms?
13. What related-record types must be returned, and under what authorization?
14. Is one-hop retrieval enough, or are variable-depth ownership/fraud paths required?
15. Which actions require dual control?
16. What retention and legal-hold rules apply to raw data, decisions, queries, and audits?

These answers affect thresholds, topology, team size, and cost more than minor library choices.

---

## 26. Final recommendation

Implement a company-first, entity-centric search platform with PostgreSQL as the authoritative identity and decision store and OpenSearch/Elasticsearch as a rebuildable search projection. Use exact identifiers before fuzzy evidence, run probabilistic linkage asynchronously with Spark/Splink, preserve every source value and match explanation, and expose a stable canonical company ID to related-record systems.

The online request should be:

```text
parse and authorize query
-> route exact identifiers
-> retrieve bounded lexical candidates
-> rerank bounded set
-> fetch canonical summary
-> fetch bounded authorized related-record summary
-> emit durable audit event
```

The ingestion request should be:

```text
preserve raw evidence
-> normalize into multiple derived forms
-> exact match
-> block candidates
-> compare features
-> probabilistically score
-> apply contradictions and thresholds
-> review when ambiguous
-> version canonical assignment
-> publish search and relationship projections
```

The most important non-technology choices are:

- Defining “same company.”
- Protecting against false merges.
- Preserving provenance.
- Building representative labels and queries.
- Keeping online work bounded.
- Designing authorization and audit into every plane.
- Proving latency and capacity on production-shaped data before committing to final sizing.

A 50–100 ms p95 company-search target is realistic, but not guaranteed by selecting a particular database. It depends on compact company projections, exact-first routing, bounded candidate retrieval, carefully designed analyzers, controlled shard fan-out, fast local storage, adequate memory, production security enabled, and representative benchmark validation.

---

## 27. Primary sources and further reading

1. PostgreSQL `pg_trgm`: https://www.postgresql.org/docs/18/pgtrgm.html
2. Elasticsearch transforms overview: https://www.elastic.co/guide/en/elasticsearch/reference/current/transform-overview.html
3. Elasticsearch transform usage and limitations: https://www.elastic.co/docs/explore-analyze/transforms/transform-usage and https://www.elastic.co/docs/explore-analyze/transforms/transform-limitations
4. Elasticsearch shard sizing: https://www.elastic.co/docs/deploy-manage/production-guidance/optimize-performance/size-shards
5. Elasticsearch rank evaluation: https://www.elastic.co/guide/en/elasticsearch/reference/current/search-rank-eval.html
6. OpenSearch security: https://docs.opensearch.org/latest/security/
7. OpenSearch Benchmark workloads: https://docs.opensearch.org/latest/benchmark/reference/workloads/parameters/
8. Splink documentation: https://moj-analytical-services.github.io/splink/
9. Splink Fellegi–Sunter guide: https://moj-analytical-services.github.io/splink/topic_guides/theory/fellegi_sunter.html
10. Splink backend guidance: https://moj-analytical-services.github.io/splink/topic_guides/splink_fundamentals/backends/backends.html
11. ICU transforms: https://unicode-org.github.io/icu/userguide/transforms/general/
12. CLDR transliteration guidelines: https://cldr.unicode.org/index/cldr-spec/transliteration-guidelines
13. LinkedIn company matching at scale: https://www.linkedin.com/blog/engineering/economic-graph/matching-external-companies-to-linkedin-s-economic-graph-at-scal
14. Vespa search sizing: https://docs.vespa.ai/en/performance/sizing-search.html
15. SolrCloud shards and indexing: https://solr.apache.org/guide/solr/latest/deployment-guide/solrcloud-shards-indexing.html
16. JanusGraph architecture: https://docs.janusgraph.org/master/getting-started/architecture/
17. JanusGraph index backends: https://docs.janusgraph.org/index-backend/
18. Neo4j scaling: https://neo4j.com/docs/operations-manual/current/scalability/scaling-with-neo4j/
19. Neo4j clustering: https://neo4j.com/docs/operations-manual/current/clustering/introduction/
20. Senzing air-gapped deployment: https://www.senzing.com/docs/quickstart/quickstart_airgapped/
21. EU DORA Regulation 2022/2554: https://eur-lex.europa.eu/eli/reg/2022/2554/oj
22. DORA delegated regulation on ICT security controls: https://eur-lex.europa.eu/eli/reg_del/2024/1774/oj
23. NIST SP 800-53: https://csrc.nist.gov/Pubs/sp/800/53/r5/upd1/Final
24. NIST SP 800-57 Part 1 Rev. 5: https://csrc.nist.gov/pubs/sp/800/57/pt1/r5/final

### Research caveats

The cited product documentation verifies individual capabilities and constraints; it does not prove end-to-end performance for this workload. Vendor/project scale descriptions are not independent capacity guarantees. Licensing, packaging, support policy, and current product behavior must be revalidated during procurement and before major upgrades. The 50–100 ms p95 target remains a benchmark hypothesis until tested with representative bank data, query distributions, concurrency, update load, authorization, TLS, audit transport, and failure conditions on the intended hardware.
