# Evaluation Metrics and Local Release Gates

## Identity resolution

The generated corpus supplies synthetic oracle labels. They are regression fixtures, not independently adjudicated bank truth.

Required local gates:

- Supported verified authoritative identifier assignment success: 100%.
- Conflicting verified same-authority identifiers automatically merged: 0.
- Fuzzy-name-only automatic merges: 0.
- Active cannot-link violations: 0.
- Automated pin replacements: 0.
- Candidate recall for supported synthetic match classes: at least 99%.
- Synthetic precision at the automatic-assignment threshold: at least 99.9%.
- Deterministic rerun/replay state differences: 0.
- Projection mismatches after convergence/rebuild: 0.

Report pairwise precision, recall, F1, false merges, false splits, review yield, score calibration by band, candidates per record (mean/p95/max), and cluster-size distribution. Break metrics down by source, country, script, and completeness when the corpus is large enough.

## Search quality

The judged-query manifest must include exact canonical ID, LEI, registration ID, domain, legal name, alias, prefix, typo, transliteration, name plus country/locality, negative status, zero-result, and bounded pathological queries.

Report:

- Exact-identifier success rate.
- Recall@1, Recall@5, and Recall@10.
- Precision@5 and Precision@10.
- Mean reciprocal rank.
- NDCG@10.
- Alias, typo, and transliteration success rates.
- Zero-result rate and first useful result.

MRR/NDCG thresholds are stored with the judged-query version and may be raised as the corpus improves. Search relevance is never interpreted as identity probability.

## Latency and throughput

Report p50/p95/p99, throughput, errors, and timeouts separately for:

- Canonical ID, LEI, registration ID, and domain lookup.
- Exact name, alias, prefix, typo, transliteration, and filtered name search.
- Search plus canonical summary.
- Profile and first one-hop relationship page.
- Ingestion acknowledgment, resolution completion, and projection freshness.

Capture stage durations for parser/policy, OpenSearch, rerank, PostgreSQL enrichment, relationship retrieval, audit enqueue, and serialization. Also record candidate count, Kafka lag, index freshness, CPU, resident memory, JVM heap/GC, disk latency/utilization, and index bytes per company.

## Test profiles

- `tiny`: developer feedback and browser demonstrations.
- `ci`: deterministic full correctness/replay/rebuild gates.
- `workstation`: approximately 100,000 companies, warm-up plus 1/4/8/16 virtual-user stages and low-rate concurrent ingestion.
- `workstation-large`: explicit opt-in with memory/disk preflight; no default capacity claim.

## Evidence language

Every report must name the hardware, generated corpus and seed, software/configuration versions, concurrency, duration, active security controls, dependency health, and failure injections. Passing a local threshold means only that the measured workstation regression gate passed. It does not prove 10M–500M capacity, the production 50–100 ms p95 target, production security controls, HA/DR, or regulatory acceptance.
