#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if [[ ! -f .env ]]; then
  cp .env.example .env
fi

mkdir -p .local/keys .generated artifacts
if [[ ! -f .local/keys/dev-private.pem ]]; then
  openssl genpkey -algorithm ED25519 -out .local/keys/dev-private.pem
  openssl pkey -in .local/keys/dev-private.pem -pubout -out .local/keys/dev-public.pem
  chmod 600 .local/keys/dev-private.pem
fi

uv sync --all-groups --no-group spark
pnpm install --frozen-lockfile=false
printf '%s\n' 'Bootstrap complete. Run: just infra-up && just migrate && just dev'
