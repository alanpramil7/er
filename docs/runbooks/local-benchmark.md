# Local Benchmark Runbook

Run inside `nix develop`:

```bash
./scripts/bench.sh
```

The script health-checks the local stack, migrates and replay-seeds the deterministic CI corpus, starts the API with a benchmark-only local token and raised local rate limit, then runs a mixed k6 workload. Results are written to `artifacts/benchmark-ci.json` and `artifacts/benchmark-ci.md`.

Override `VUS` and `DURATION` for a longer local run. These results are workstation regression evidence only. They do not validate 10M–500M scale, production TLS/IAM/HA, or the architecture's production 50–100 ms p95 hypothesis.
