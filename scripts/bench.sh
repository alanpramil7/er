#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
api_pid=""
cleanup() {
  if [[ -n "$api_pid" ]]; then
    kill "$api_pid" >/dev/null 2>&1 || true
    wait "$api_pid" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

just infra-up
just migrate
just seed ci

TOKEN=$(uv run python - <<'PY'
from datetime import UTC, datetime, timedelta
from pathlib import Path
import jwt
now = datetime.now(UTC)
print(jwt.encode({
  "sub": "benchmark-analyst",
  "iss": "company-resolver-local",
  "aud": "company-resolver",
  "iat": now,
  "exp": now + timedelta(hours=1),
  "roles": ["search_analyst"],
  "residency_partitions": ["UK", "EU"],
  "classification_ceiling": "INTERNAL",
  "purposes": ["CUSTOMER_SERVICE"],
  "source_systems": ["registry", "kyc", "crm", "payments"],
}, Path('.local/keys/dev-private.pem').read_text(), algorithm='EdDSA'))
PY
)

APP_ENV=test SEARCH_RATE_LIMIT_PER_MINUTE=100000 uv run company-resolver-api >artifacts/api-benchmark.log 2>&1 &
api_pid=$!
for _ in $(seq 1 60); do
  curl -fsS http://127.0.0.1:8000/internal/health/ready >/dev/null 2>&1 && break
  kill -0 "$api_pid" 2>/dev/null || { printf '%s\n' 'API exited before benchmark.' >&2; exit 1; }
  sleep 1
done
curl -fsS http://127.0.0.1:8000/internal/health/ready >/dev/null
TOKEN="$TOKEN" k6 run tools/benchmarks/search.js
