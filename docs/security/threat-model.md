# Threat Model

## Assets

- Canonical legal-entity identities, versions, assignments, decisions, evidence, and constraints.
- Raw source observations and provenance.
- Search projections and related-record summaries.
- Stewardship operations, approvals, and reversals.
- Authorization policy, workload credentials, signing keys, and encryption keys.
- Security audit events, backups, snapshots, and replay logs.

## Trust zones

The reference system models ingress, application, data, analytics, administration, and monitoring zones as separate interfaces and identities. Local Compose binds infrastructure to loopback, but it does not prove production network segmentation.

## Primary threats and controls

| Threat | Control in the reference system | Production control still required |
|---|---|---|
| Unauthorized lookup | Signed identity, purpose policy, mandatory residency/classification/source filters | Bank IAM, session assurance, workforce lifecycle |
| Query injection | Application-owned bounded AST; no raw Lucene/OpenSearch syntax | Gateway/WAF validation and security testing |
| Cross-residency leakage | Scope-bound filters in PostgreSQL and OpenSearch interfaces | Network/data-plane residency enforcement |
| Hidden-record inference | Unauthorized and absent resources share externally safe behavior | Timing analysis and gateway normalization |
| Bulk enumeration | Query/result/page caps, audit signals, application rate-control seam | Distributed rate limiting and SIEM detection |
| Cache leakage | No shared result cache in v1 | Scope/version-aware keys if a cache is introduced |
| False merge contamination | Exact-first rules, contradictions, cannot-links, pins, review bands, dual control | Representative labels, model-risk approval, production thresholds |
| Decision tampering | Immutable decisions/evidence, optimistic versions, idempotency, audit outbox | Database activity monitoring and privileged-access management |
| Malicious mass merge/split | Preview hashes, expected versions, separate approver, reversible events | Workflow segregation, approval policy, break-glass governance |
| Poisoned source feed | Schema validation, immutable raw archive, authority tiers, replayability | Source authentication, feed contracts, anomaly detection |
| Event replay/duplication | Transactional outbox, idempotency, processed-event ledger, stale-version rejection | Broker quorum, retention, ACLs, multi-site recovery |
| Search projection corruption | Rebuild from PostgreSQL, hashes, reconciliation, alias-gated rebuild | Snapshot isolation, cluster security, recovery exercises |
| Sensitive logging | Protected query hashes and structured safe audit fields | Central log classification, retention, SIEM access controls |
| Audit loss/tampering | PostgreSQL audit outbox and immutable-style object archive path | WORM-capable storage and independent security administration |
| Credential compromise | Short-lived signed local tokens and separate logical roles | Workload identity, mTLS, HSM/KMS, rotation and revocation |
| Backup/snapshot exfiltration | No secrets in source; documented backup boundary | Encryption, isolated credentials, monitored restores |
| Supply-chain compromise | Nix/uv/pnpm locks, pinned container versions, SBOM command | Internal signed mirrors, provenance verification, promotion controls |
| Expensive-query denial | Clause/fuzzy/candidate/fan-out/time limits | Gateway quotas, cluster circuit breakers, capacity alarms |

## Security invariants

1. Search relevance never authorizes access and never determines identity.
2. Authorization scope is mandatory at protected read interfaces.
3. A fuzzy-only name, address, phone, or domain match cannot automatically merge legal entities.
4. Conflicting authoritative identifiers and active cannot-links prohibit automatic assignment.
5. Raw evidence, decisions, assignments, and audit history are not physically deleted by normal workflows.
6. Sensitive stewardship operations require a distinct approver when policy says dual control.
7. Projection events cannot overwrite a newer entity version.
8. Ordinary logs and traces do not contain unrestricted source payloads or raw protected queries.

## Abuse and security test cases

The automated suite covers malformed and injected query syntax, invalid/expired/wrong-audience tokens, unsupported fields, purpose violations, cross-residency/classification reads, cursor tampering, self-approval, duplicate/reordered events, and protected audit contents. Production testing must add gateway bypass, distributed enumeration, certificate failure, snapshot access, secret rotation, node compromise, and network-partition scenarios.
