# Windows Setup and Run Guide

The supported Windows workflow is **Windows 11 + WSL2 + Docker Desktop**. The application and test commands use Nix, Bash, Python, Node, Java, and Linux containers, so running the repository inside WSL2 is more reliable than native PowerShell.

## 1. Enable WSL2

Open an elevated PowerShell terminal:

```powershell
wsl --install -d Ubuntu
```

Restart Windows if requested, then open Ubuntu and create the Linux user account.

Check that WSL2 is active:

```powershell
wsl --status
wsl --list --verbose
```

The Ubuntu distribution should show version `2`.

## 2. Install Docker Desktop

Install Docker Desktop for Windows and enable:

- **Use the WSL 2 based engine**.
- **Resources → WSL Integration → Ubuntu**.

Docker Desktop should be running before project commands are used.

Inside the Ubuntu/WSL terminal, verify:

```bash
docker version
docker compose version
docker info
```

Do not install a second Docker daemon inside Ubuntu when Docker Desktop WSL integration is enabled.

## 3. Recommended WSL resources

The full local stack includes PostgreSQL, OpenSearch, Kafka, MinIO, the API, Vite, and browser tests. Allocate at least 8 GiB memory and 4 processors; 12 GiB and 8 processors are more comfortable.

Create or edit `%UserProfile%\.wslconfig` from Windows:

```ini
[wsl2]
memory=12GB
processors=8
swap=4GB
```

Apply changes from PowerShell:

```powershell
wsl --shutdown
```

Restart Docker Desktop and reopen Ubuntu.

## 4. Install Git and basic tools in WSL

Inside Ubuntu:

```bash
sudo apt update
sudo apt install -y git curl xz-utils ca-certificates openssh-client
```

For predictable Linux line endings:

```bash
git config --global core.autocrlf input
```

## 5. Configure GitHub SSH access

If an SSH key is not already configured inside WSL:

```bash
ssh-keygen -t ed25519 -C "YOUR_EMAIL"
cat ~/.ssh/id_ed25519.pub
```

Add the displayed public key to GitHub, then verify:

```bash
ssh -T git@github.com
```

## 6. Install Nix inside WSL

Use the official Nix installer from the Ubuntu/WSL terminal:

```bash
sh <(curl -L https://nixos.org/nix/install) --daemon
```

Close and reopen the Ubuntu terminal. Verify:

```bash
nix --version
```

If `nix develop` reports that flakes are disabled, create `~/.config/nix/nix.conf` containing:

```text
experimental-features = nix-command flakes
```

Then reopen the terminal.

## 7. Clone the repository

Clone inside the WSL Linux filesystem, such as `~/projects`. Avoid `/mnt/c/...` because container bind mounts, Node installs, and Python environments are substantially slower there.

```bash
mkdir -p ~/projects
cd ~/projects
git clone git@github.com:alanpramil7/er.git
cd er
```

## 8. Bootstrap and start Docker Compose

```bash
nix develop
just bootstrap
just infra-up
just migrate
just seed tiny
just dev
```

`just infra-up` starts and initializes:

- PostgreSQL
- OpenSearch
- Apache Kafka in KRaft mode
- MinIO S3-compatible object storage

Check status:

```bash
just infra-status
```

Windows can access WSL-published ports through `localhost`:

- UI: <http://localhost:5173>
- API: <http://localhost:8000>
- OpenAPI: <http://localhost:8000/docs>
- MinIO console: <http://localhost:59001>
- OpenSearch: <http://localhost:59200>

## 9. Run tests and verification

Complete verification:

```bash
nix develop
just verify
```

Individual suites:

```bash
just test-unit
just test-contract
just test-security
just test-integration
just test-ui
just test-e2e
```

Latency benchmark:

```bash
./scripts/bench.sh
```

Results are written under `artifacts/`.

## 10. Stop or reset

Preserve data volumes:

```bash
just infra-down
```

Remove all project Docker volumes and local database/search/object-store data:

```bash
just infra-reset
```

## Docker Compose without starting the application

The infrastructure can be controlled directly if needed:

```bash
docker compose -f infra/compose.yaml up -d --wait postgres kafka minio opensearch
docker compose -f infra/compose.yaml ps
docker compose -f infra/compose.yaml logs --tail=200 opensearch
docker compose -f infra/compose.yaml down
```

Use `just infra-up` for normal work because it also initializes Kafka topics, MinIO buckets, versioning, and safe local OpenSearch disk settings.

## Troubleshooting

### Docker command is unavailable in WSL

Open Docker Desktop and enable WSL integration for the Ubuntu distribution. Then run:

```powershell
wsl --shutdown
```

Restart Docker Desktop and Ubuntu.

### OpenSearch exits with code 137

Increase Docker Desktop/WSL memory. Confirm available memory inside WSL:

```bash
free -h
docker stats
```

### Ports are already occupied

From PowerShell:

```powershell
Get-NetTCPConnection -State Listen | Where-Object LocalPort -in 5173,8000,55432,59000,59001,59092,59200
```

Stop the conflicting application, or change both `infra/compose.yaml` and `.env` consistently.

### Nix build is slow on `/mnt/c`

Move the repository to `~/projects/er` inside WSL. Do not keep `.venv`, `node_modules`, PostgreSQL, or OpenSearch files on a Windows-mounted path.

### Docker Desktop disk is full

Inspect usage:

```bash
docker system df
```

Use `just infra-reset` to remove only this project's named volumes. Do not use broad Docker pruning if unrelated projects must be preserved.

## Native Windows note

Native PowerShell execution without WSL is not a supported path for the complete stack because the project uses Nix and Bash orchestration. Docker Desktop can run the stateful containers natively, but the API, workers, test suite, Spark tooling, and Playwright setup should be run from WSL2.
