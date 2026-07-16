# Docker Local Stack Setup

The application processes run from the Nix development shell. PostgreSQL, OpenSearch, Apache Kafka, and MinIO run in Docker Compose using `infra/compose.yaml`.

## Requirements

- Docker Engine 24 or newer.
- Docker Compose v2 (`docker compose`, not the legacy `docker-compose` Python command).
- At least 4 CPU cores, 8 GiB free memory, and 40 GiB free disk for comfortable local operation.
- `vm.max_map_count` of at least `262144` for OpenSearch. The recommended local value is `1048576`.
- The current user must be allowed to access the Docker daemon.

Verify the host before starting:

```bash
docker version
docker compose version
docker info
cat /proc/sys/vm/max_map_count
```

## NixOS host configuration

Add the following to the host NixOS configuration, replacing `YOUR_USER`:

```nix
{
  virtualisation.docker.enable = true;
  users.users.YOUR_USER.extraGroups = [ "docker" ];
  boot.kernel.sysctl."vm.max_map_count" = 1048576;
}
```

Apply the host configuration using the normal NixOS deployment workflow, then log out and back in so the Docker group membership is refreshed.

Confirm access without `sudo`:

```bash
docker info
docker run --rm hello-world
```

The project flake supplies the Docker Compose client and other project tools, but enabling the Docker daemon remains a host-level operation.

## Start the infrastructure

```bash
nix develop
just bootstrap
just infra-up
```

`just infra-up`:

1. Starts the four stateful services.
2. Waits for their health checks.
3. Applies safe local OpenSearch disk-watermark settings.
4. Creates Kafka topics.
5. Creates and versions the MinIO raw-evidence and audit buckets.

Inspect status and logs:

```bash
just infra-status
just infra-logs postgres
just infra-logs opensearch
just infra-logs kafka
just infra-logs minio
```

## Local services and ports

All published ports bind to `127.0.0.1` only.

| Service | Host address | Purpose |
|---|---|---|
| PostgreSQL | `127.0.0.1:55432` | Canonical identity and decisions |
| OpenSearch | `http://127.0.0.1:59200` | Company search projection |
| Kafka | `127.0.0.1:59092` | Durable change transport |
| MinIO S3 | `http://127.0.0.1:59000` | Raw evidence and audit objects |
| MinIO console | `http://127.0.0.1:59001` | Local object-store administration |

Development credentials and connection URLs are documented in `.env.example`. They are local-only credentials and must not be used in a production deployment.

## Initialize and run the application

```bash
just migrate
just seed tiny
just dev
```

Open:

- UI: <http://127.0.0.1:5173>
- API: <http://127.0.0.1:8000>
- OpenAPI: <http://127.0.0.1:8000/docs>

## Verification and benchmarks

```bash
just verify
./scripts/bench.sh
```

The verification command starts or reuses the project Compose services, initializes dependencies, runs all automated tests, and stops only services it started itself.

## Stop or reset

Stop containers while preserving named volumes:

```bash
just infra-down
```

Delete the project containers and all project Docker volumes:

```bash
just infra-reset
```

`just infra-reset` permanently removes the local PostgreSQL, OpenSearch, Kafka, and MinIO project data. It does not target unrelated Docker resources.

## Troubleshooting

### Docker permission denied

Confirm the user belongs to the `docker` group, then log out and back in:

```bash
id
docker info
```

### OpenSearch exits or reports an index-creation block

Check available memory/disk and logs:

```bash
just infra-logs opensearch
docker system df
df -h
```

The Compose file caps OpenSearch memory and `just infra-up` clears stale local index-creation blocks while configuring free-space watermarks. If the host is genuinely low on disk, free space before retrying.

### Port already in use

Identify the process or container using the port and stop it, or adjust the loopback port mapping in `infra/compose.yaml` and the corresponding `.env` URL.

### Clean recovery

For disposable local data only:

```bash
just infra-reset
just infra-up
just migrate
just seed tiny
```

Production deployment requires TLS/mTLS, authenticated OpenSearch and Kafka, bank-managed keys, HA, backups, private networking, and separate workload identities. See `docs/security/local-vs-production.md`.
