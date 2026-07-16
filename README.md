# Company Entity Resolver

A locally runnable, production-shaped reference implementation of the banking-grade company entity resolver and Gmail-style company search described in [`COMPANY_ENTITY_RESOLVER_ARCHITECTURE.md`](COMPANY_ENTITY_RESOLVER_ARCHITECTURE.md).

The system treats one canonical company as one legal entity. PostgreSQL owns canonical identity and decisions; OpenSearch is a rebuildable search projection; Kafka carries durable changes; S3-compatible storage preserves raw evidence; Splink supports offline probabilistic evaluation; and the online path remains bounded.

## Setup guides

- [Docker and Docker Compose setup](docs/runbooks/docker-local-stack.md)
- [Windows 11 + WSL2 + Docker Desktop with Nix (recommended)](docs/runbooks/windows-setup.md)
- [Windows 11 + WSL2 + Docker Desktop without Nix](docs/runbooks/windows-without-nix.md)
- [Local benchmark runbook](docs/runbooks/local-benchmark.md)

Docker Engine with Compose v2, at least 4 CPU cores, 8 GiB available memory, and sufficient free disk for OpenSearch are required. Nix is the recommended reproducible toolchain, but a documented manual Windows/WSL2 setup is also available.

## Local quick start

```bash
git clone git@github.com:alanpramil7/er.git
cd er
nix develop
just bootstrap
just infra-up
just migrate
just seed tiny
just dev
```

- API: <http://127.0.0.1:8000>
- Web: <http://127.0.0.1:5173>
- OpenAPI: <http://127.0.0.1:8000/docs>
- MinIO console: <http://127.0.0.1:59001>

Run the complete local evidence suite with `just verify`.

## Evidence boundary

Local results are regression evidence for this workstation and generated corpus. They do not prove the architecture's 10M–500M scale target, production HA/DR, bank IAM/KMS integration, regulatory acceptance, or the 50–100 ms production p95 goal. Generated reports state the tested corpus, hardware, concurrency, security settings, and missing production controls.

## Task 8 core status

Implemented: deterministic real-service startup/initialization, Alembic head migration, replay-safe synthetic seed/normalize/resolve/publish/project flows, invariant verification with JSON and Markdown artifacts, Kafka plus versioned-MinIO audit archival, real HTTP core-flow coverage, projection-state rebuild repair, and NixOS Chromium-backed Playwright execution.

Current local limitation: verification uses bounded `tiny` (50 records) and `ci` (150 records) corpora so it remains a developer regression gate, not task #9 scale or performance evidence. Stewardship remains covered primarily at the module/integration boundary; the UI's full stewardship HTTP surface is not yet exposed.
