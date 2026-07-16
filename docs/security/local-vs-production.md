# Local Reference System vs Production Banking Deployment

The local stack proves software behavior on one NixOS workstation. It is intentionally not represented as a certified production topology.

| Capability | Local implementation | Production validation required |
|---|---|---|
| Developer environment | Locked Nix flake, uv and pnpm locks | Internal mirrors, signed artifacts, offline promotion |
| PostgreSQL | Single container, real constraints/transactions | HA topology, synchronous replication, PITR, encrypted backups, failover fencing |
| OpenSearch | Single node, local security disabled | TLS/mTLS, security plug-in, roles, multi-node fault domains, encrypted snapshots |
| Kafka | Single KRaft node | Replicated quorum, ACLs, TLS, retention, recovery and site failover |
| S3-compatible storage | Local MinIO buckets with versioning | Bank-operated object storage, CMK/HSM, immutability/legal hold, cross-site recovery |
| Identity | Local Ed25519 development tokens | Bank OIDC/SAML, workload identity, PAM, break-glass, revocation |
| Authorization | RBAC/purpose/residency/classification policy module | Enterprise policy integration and legal/compliance approval |
| Encryption | Loopback transport and local filesystem controls | Bank TLS profile, mTLS, storage/WAL/snapshot encryption, key separation and rotation |
| Audit | Durable database outbox and object archive path | WORM/tamper-evident archive, SIEM integration, independent access administration |
| Resolution | Synthetic labels, exact rules, interpretable scoring | Adjudicated bank labels, model-risk governance, jurisdiction-specific thresholds |
| Search relevance | Synthetic judged queries and real OpenSearch | Production query corpus, language/script coverage, analyst relevance judgments |
| Capacity | Tiny/CI/workstation generated profiles | 10M–500M production-shaped data, target concurrency and indexing load |
| Latency | Local p50/p95/p99 regression evidence | Gateway, IAM, TLS, shard fan-out, hardware, node loss, recovery, 2x peak load |
| HA/DR | Restart/replay/rebuild simulations | Measured RPO/RTO, site outage, network partition, corrupted snapshot, raw replay |
| Network zoning | Loopback-only ports and module seams | Firewalls, default-deny egress, administration and analytics zone separation |
| Compliance | Technical control mapping | Applicable legal/regulatory determination and formal approval |

## Prohibited claims

Reports and UI copy must not claim that this workstation demonstrates:

- 10M–500M record capacity.
- The production 50–100 ms p95 target.
- Multi-site high availability or a measured bank RPO/RTO.
- HSM/KMS, WORM, production mTLS, or bank IAM integration.
- Regulatory certification.
- Production false-merge or false-split rates from synthetic labels.

Generated evidence must identify the code/configuration versions, corpus seed and size, machine resources, concurrency, dependency versions, enabled security controls, and omitted production conditions.
