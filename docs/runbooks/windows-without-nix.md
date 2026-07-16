# Windows Setup Without Nix

This path runs the project in **WSL2 Ubuntu** with Docker Desktop, but installs Python, Node.js, Java, and supporting tools manually. The Nix-based Windows instructions remain available in `windows-setup.md` and are the recommended reproducible workflow.

Native PowerShell is not currently supported because project orchestration and test scripts use Linux/Bash.

## 1. Install WSL2 and Docker Desktop

In Administrator PowerShell:

```powershell
wsl --install -d Ubuntu
```

Install Docker Desktop, enable the WSL2 engine, and enable WSL integration for Ubuntu.

Inside Ubuntu:

```bash
docker version
docker compose version
docker info
```

## 2. Install host dependencies in Ubuntu

```bash
sudo apt update
sudo apt install -y \
  git curl ca-certificates openssh-client \
  build-essential pkg-config \
  python3.12 python3.12-venv \
  openjdk-17-jdk \
  libicu-dev \
  postgresql-client \
  jq openssl
```

Install `uv`:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.local/bin/env
```

Install Node.js 24 and pnpm:

```bash
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash
source ~/.nvm/nvm.sh
nvm install 24
nvm use 24
corepack enable
corepack prepare pnpm@10.13.1 --activate
```

Verify:

```bash
python3.12 --version
uv --version
node --version
pnpm --version
java -version
```

## 3. Clone and bootstrap

Clone inside the WSL filesystem rather than `/mnt/c`:

```bash
mkdir -p ~/projects
cd ~/projects
git clone git@github.com:alanpramil7/er.git
cd er
./scripts/bootstrap.sh
```

For browser tests:

```bash
cd web
pnpm exec playwright install --with-deps chromium
cd ..
```

## 4. Start Docker Compose infrastructure

```bash
docker compose -f infra/compose.yaml up -d --wait \
  postgres kafka minio opensearch
```

Apply the local OpenSearch settings:

```bash
curl -fsS -X PUT \
  http://127.0.0.1:59200/_cluster/settings \
  -H 'Content-Type: application/json' \
  -d '{
    "persistent": {
      "cluster.blocks.create_index": null,
      "cluster.routing.allocation.disk.watermark.low": "10gb",
      "cluster.routing.allocation.disk.watermark.high": "5gb",
      "cluster.routing.allocation.disk.watermark.flood_stage": "2gb"
    }
  }'
```

Initialize Kafka topics and MinIO buckets:

```bash
docker compose -f infra/compose.yaml run --rm --no-deps kafka-init
docker compose -f infra/compose.yaml run --rm --no-deps minio-init
```

## 5. Migrate and seed

```bash
uv run alembic upgrade head
uv run company-resolver-cli seed --profile tiny
```

## 6. Run the application

Use four WSL terminals from the repository.

API:

```bash
APP_ENV=test uv run company-resolver-api
```

Event publisher:

```bash
uv run company-resolver-worker
```

Projection worker:

```bash
uv run company-resolver-projector
```

Web UI:

```bash
pnpm --dir web dev --host 127.0.0.1
```

Open:

- UI: <http://localhost:5173>
- API: <http://localhost:8000>
- OpenAPI: <http://localhost:8000/docs>
- MinIO console: <http://localhost:59001>

## 7. Run tests

```bash
uv run ruff check src tests tools
uv run basedpyright
uv run pytest tests/unit
uv run pytest -m contract tests/contract
uv run pytest tests/security
uv run pytest -m integration tests/integration
pnpm --dir web lint
pnpm --dir web test
pnpm --dir web test:e2e
```

The complete `scripts/verify.sh` and `scripts/bench.sh` commands can also run without Nix once all tools they invoke—including `just` and `k6`—are installed manually. Otherwise, run the individual commands above.

## 8. Stop or reset

Preserve volumes:

```bash
docker compose -f infra/compose.yaml down
```

Delete project volumes:

```bash
docker compose -f infra/compose.yaml down --volumes --remove-orphans
```

## Trade-off

Without Nix, the developer is responsible for keeping Python 3.12, Node.js 24, pnpm 10, Java 17, ICU, Chromium, and other tools compatible. Use the Nix workflow in `windows-setup.md` when reproducibility is more important than avoiding Nix.
