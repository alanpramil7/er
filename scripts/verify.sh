#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
compose=(docker compose -f infra/compose.yaml)
started_infra=0
api_pid=""
cleanup() {
  if [[ -n "$api_pid" ]]; then
    kill "$api_pid" >/dev/null 2>&1 || true
    wait "$api_pid" >/dev/null 2>&1 || true
  fi
  if (( started_infra == 1 )); then
    "${compose[@]}" stop >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

if [[ -z "$("${compose[@]}" ps --status running -q postgres kafka minio opensearch 2>/dev/null)" ]]; then
  started_infra=1
fi

just infra-up
just migrate
just seed ci
just lint
just test-unit
just test-contract
just test-security
just test-integration
just test-ui
uv run company-resolver-cli verify --profile ci
uv run company-resolver-cli projection reconcile

APP_ENV=test uv run company-resolver-api >artifacts/api-e2e.log 2>&1 &
api_pid=$!
for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:8000/internal/health/ready >/dev/null; then
    break
  fi
  if ! kill -0 "$api_pid" 2>/dev/null; then
    printf '%s\n' 'API exited before becoming ready.' >&2
    exit 1
  fi
  sleep 1
done
curl -fsS http://127.0.0.1:8000/internal/health/ready >/dev/null
uv run pytest -m e2e tests/e2e
pnpm --dir web test:e2e

printf '%s\n' 'Deterministic real-infrastructure verification completed successfully.'
