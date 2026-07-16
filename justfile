set dotenv-load := true
set shell := ["bash", "-euo", "pipefail", "-c"]

compose := "docker compose -f infra/compose.yaml"

bootstrap:
    ./scripts/bootstrap.sh

infra-up:
    {{compose}} up -d --wait postgres kafka minio opensearch
    curl -fsS -X PUT http://127.0.0.1:59200/_cluster/settings -H 'Content-Type: application/json' -d '{"persistent":{"cluster.blocks.create_index":null,"cluster.routing.allocation.disk.watermark.low":"10gb","cluster.routing.allocation.disk.watermark.high":"5gb","cluster.routing.allocation.disk.watermark.flood_stage":"2gb"}}' >/dev/null
    {{compose}} run --rm --no-deps kafka-init
    {{compose}} run --rm --no-deps minio-init

infra-status:
    {{compose}} ps

infra-logs service="":
    {{compose}} logs --tail=200 {{service}}

infra-down:
    {{compose}} down

infra-reset:
    {{compose}} down --volumes --remove-orphans

migrate:
    uv run alembic upgrade head

migrate-down:
    uv run alembic downgrade base

seed profile="tiny":
    uv run company-resolver-cli seed --profile {{profile}}

dev:
    process-compose up

format:
    uv run ruff format src tests tools
    uv run ruff check --fix src tests tools
    pnpm --dir web format

lint:
    uv run ruff check src tests tools
    uv run basedpyright
    pnpm --dir web lint

test-unit:
    uv run pytest tests/unit

test-integration:
    uv run pytest -m integration tests/integration

test-contract:
    uv run pytest -m contract tests/contract

test-security:
    uv run pytest tests/security

test-ui:
    pnpm --dir web test

test-e2e:
    uv run pytest -m e2e tests/e2e
    pnpm --dir web test:e2e

evaluate-resolution profile="ci":
    uv run company-resolver-cli evaluate resolution --profile {{profile}}

evaluate-search profile="ci":
    uv run company-resolver-cli evaluate search --profile {{profile}}

reconcile:
    uv run company-resolver-cli projection reconcile

projection-rebuild:
    uv run company-resolver-cli projection rebuild

batch-duckdb:
    uv run company-resolver-batch resolve --backend duckdb

batch-spark:
    ./scripts/run-spark.sh

bench-smoke:
    k6 run tools/benchmarks/search.js

bench-workstation:
    test "${ALLOW_RESOURCE_INTENSIVE:-}" = "1" || { printf '%s\n' 'Set ALLOW_RESOURCE_INTENSIVE=1 to run the workstation benchmark.' >&2; exit 2; }
    uv run company-resolver-cli seed --profile workstation
    k6 run -e PROFILE=workstation tools/benchmarks/search.js

reports:
    uv run company-resolver-cli reports build

sbom:
    syft dir:. -o cyclonedx-json=artifacts/sbom.json

verify:
    ./scripts/verify.sh

clean-generated:
    rm -rf .generated/* artifacts/* web/playwright-report web/test-results
    touch artifacts/.gitkeep
