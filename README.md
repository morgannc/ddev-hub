<p align="center">
  <img src="docs/assets/ddev-hub.png" alt="DDEV Hub dashboard" width="900">
</p>

<h1 align="center">DDEV Hub</h1>

<p align="center">
  An open-source web console to manage every DDEV project on your machine.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/DDEV-1.24%2B-02a8ef" alt="Requires DDEV 1.24+">
  <img src="https://img.shields.io/badge/stack-FastAPI%20%2B%20React%20%2B%20SQLite-4f46e5" alt="Stack">
</p>

---

DDEV Hub is a web application that installs **as a DDEV project** (`ddev-hub`)
on any machine where DDEV runs. It discovers the DDEV projects on the machine,
shows their live status and resource usage, and lets authenticated users start,
stop, restart, and read the logs of those projects from a single place.

- **Auto-discovery** of every DDEV project, with live status (started, stopped,
  degraded, missing) and container health.
- **Single-click start / stop / restart**, including bulk actions, with a
  cancelled-safe job queue and follow-along logs.
- **Real-time metrics** for the host and per project (CPU, memory, disk,
  containers) streamed over Server-Sent Events.
- **Multi-user**, with a fixed Admin / Viewer role model, sessions, CSRF
  protection, rate limiting, and a full audit trail with CSV export.
- **Bilingual UI** (English / French).

The product name is **DDEV Hub**; the DDEV project and repository are
`ddev-hub`.

## Architecture at a glance

DDEV Hub runs two containers with strictly separated roles:

```
Browser --HTTPS--> ddev-router --> [web] nginx + React + FastAPI + SQLite
                                         |
                                         | HTTP over a shared Unix socket + token
                                         v
                                  [hub-agent] (no ports, no routing labels)
                                         |
                                         +-- Docker socket, ddev CLI, ~/.ddev (RO),
                                             project root (RW), host /proc and /
```

- **web** is the only exposed container. It serves the React frontend, the
  FastAPI API, authentication, jobs, and the SQLite database. It has no Docker
  socket, no ddev CLI, no access to `~/.ddev`, and no access to the project
  directories. It cannot read or change project state by itself.
- **hub-agent** is the only privileged component. It listens on the Unix
  socket `/run/hub/agent.sock` inside the shared `hub-socket` volume and
  exposes a closed list of commands only: health, system information, project
  state, start/stop/restart, project logs, the event stream, and rescan. Every
  request must carry the `X-Hub-Agent-Token` header, read from
  `/run/hub/token` (mode 0600). The agent has no published port and no routing
  labels, so it is not reachable from the network.

The agent accepts actions only for project names matching
`^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$` that are present in the DDEV registry, and
always refuses the `ddev-hub` project itself. Commands run through
`asyncio.create_subprocess_exec` with an argument list, never through a shell.
See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and
[`docs/AGENT_API.md`](docs/AGENT_API.md) for the full trust model and protocol.

## Requirements

- DDEV **1.24 or newer**.
- Docker (Docker Desktop on macOS, Docker Engine on Linux).
- macOS or Linux. Windows is supported through WSL2.
- DDEV Hub itself is a DDEV project: all tooling runs through `ddev`.

Python, Node.js, Playwright, and the test dependencies are installed inside
the containers. Do not install them on the host.

## Install and quick start

```bash
git clone <repository-url> ddev-hub
cd ddev-hub
cp .ddev/.env.example .ddev/.env
# Edit .ddev/.env for your host (see the configuration table below).
ddev start
ddev hub-adduser you@example.com --admin
ddev hub-build
```

Open <https://ddev-hub.ddev.site> and sign in with the account created by
`hub-adduser`. The password is requested interactively and is never passed as
an argument.

The `Makefile` wraps the same steps: `make install` creates `.ddev/.env` if
missing, starts the stack, builds the frontend, and prints the status.

For a public server, add the domain served by the DDEV router and restart:

```bash
ddev hub-domain hub.example.com
ddev restart
```

`HUB_ALLOWED_IPS` is strongly recommended on any reachable host. Without it,
nginx does not filter client addresses and the admin UI displays a warning.
A VPN or a private network in front of DDEV Hub is the preferred deployment.

## Configuration

DDEV injects the `HUB_*` variables into the project containers. Copy
`.ddev/.env.example` to `.ddev/.env` and change values there; a change requires
`ddev restart`.

| Variable | Default | Purpose |
|---|---|---|
| `HUB_PROJECTS_ROOT` | `/home` | Host directory containing the DDEV projects; mounted into the agent. Only projects below this root can be started from the hub. |
| `HUB_DDEV_VERSION` | `v1.25.6` | DDEV CLI version baked into the `hub-agent` image at build time. Set it to the host `ddev --version` and rebuild the agent after a DDEV upgrade. |
| `HUB_ALLOWED_IPS` | empty | Comma-separated IP addresses or CIDR ranges allowed by nginx. Empty disables IP filtering. |
| `HUB_DISK_MOUNTS` | `/` | Host paths watched for disk usage, comma-separated, each as `path` or `path:Label`. |
| `HUB_HOST_PROC` | `/proc` | Host proc filesystem mounted read-only at `/host/proc`. On macOS, point it at the proc filesystem exposed by the Docker VM (usually `/proc`); override only when Docker Desktop exposes a different path. |
| `HUB_HOST_ROOT` | `/` | Host root mounted read-only at `/hostfs` for disk usage. On macOS, keep the Docker VM root (`/`) unless disk stats must target another host path. |
| `HUB_AGENT_ALLOWED_PROJECTS` | empty | Comma-separated project names the agent may start, stop, or restart. Empty allows all projects; reads always remain available. |
| `HUB_JOB_CONCURRENCY` | `2` | Number of concurrent jobs. |
| `HUB_ENRICH_CONCURRENCY` | `6` | Concurrent project enrichments in the agent, clamped to 1 to 16. Lower it on a small host; raise it to fill descriptions and URLs faster on a large registry. |
| `HUB_STARTUP_SIZES_DELAY` | `60` | Delay in seconds before the first directory-size measurement, so startup is not spent walking large project trees. |
| `HUB_SIZES_PER_TICK` | `8` | Maximum projects measured per 60 s sizes tick (minimum 1). Sizes fill in progressively over several minutes on a large host. |
| `HUB_SESSION_TTL` | `12h` | Sliding session lifetime (for example `30m`, `12h`, `7d`). |
| `HUB_DEFAULT_LANGUAGE` | `en` | Default UI language, `en` or `fr`. |
| `HUB_DEV` | `0` | Set to `1` to enable the Vite development daemon on port 5174. |
| `HUB_PUBLIC_URL` | `https://ddev-hub.ddev.site` | Optional public URL shown in the UI and in `GET /api/system/info`. |

`.ddev/.env` is local and secret: it is gitignored and must never be
committed. Only `.ddev/.env.example` belongs in the repository.

**In development, `HUB_AGENT_ALLOWED_PROJECTS=hub-e2e` is mandatory.** The E2E
runner verifies this exact line before starting Playwright, so that an
automated scenario can never act on another project. Never change this value
for debugging; use the manual tests in [`docs/TESTING.md`](docs/TESTING.md)
instead.

## Commands

| Command | Runs in | Purpose |
|---|---|---|
| `ddev hub-status` | web | Show web API, agent, hub version, and IP filtering status. |
| `ddev hub-adduser <email> [--admin]` | web | Create a user; the first admin uses `--admin`. |
| `ddev hub-passwd <email>` | web | Change a user password interactively. |
| `ddev hub-users [--disable EMAIL] [--enable EMAIL]` | web | List users, or enable/disable one. |
| `ddev hub-build` | web | Install frontend dependencies and build `web/dist`. |
| `ddev hub-test` | web | Run ruff, mypy, pytest, frontend lint, typecheck, and vitest. |
| `ddev hub-domain <fqdn>` | host | Add a public domain to the gitignored `.ddev/config.local.yaml` and restart DDEV. |
| `ddev hub-e2e-setup` | host | Create and start the `hub-e2e` test project. |
| `ddev hub-e2e` | web | Run the Playwright end-to-end suite against `hub-e2e`. |
| `ddev hub-e2e-teardown` | host | Delete the `hub-e2e` project and its directory. |

`hub-domain` accepts `--remove <fqdn>` and is idempotent. It only touches
`.ddev/config.local.yaml`; it never reads or modifies `.ddev/.env`. In a
non-interactive session DDEV is restarted with `DDEV_NONINTERACTIVE=true`, so
the domain must already resolve through DNS (for example a wildcard record).

### Makefile shortcuts

The root `Makefile` wraps the commands above so everyday tasks do not require
memorising them. Every target runs on the host and only calls `ddev`; nothing
is installed on the host. Run `make help` for the full list.

| Target | Purpose |
|---|---|
| `make install` | First install: create `.ddev/.env` if missing, `ddev start`, build the frontend, show status. |
| `make rebuild` | Rebuild dependencies and frontend, then restart the whole instance (for each deployment). |
| `make up` / `make down` / `make restart` | Start, stop, or restart the project. |
| `make status` / `make logs` / `make ps` | Status, tailed logs, container description. |
| `make build` | Build the frontend into `web/dist`. |
| `make test` | Full `ddev hub-test` (ruff, mypy, pytest, lint, typecheck, vitest). |
| `make test-agent` / `make test-backend` | One side's static checks and pytest with coverage. |
| `make test-e2e` | `hub-e2e-setup`, `hub-e2e`, `hub-e2e-teardown` in one go. |
| `make adduser EMAIL=... [ADMIN=1]` | Create a user, admin when `ADMIN=1`. |
| `make passwd EMAIL=...` | Change a password. |
| `make users [EMAIL=... ENABLE=0\|1]` | List users or enable/disable one. |
| `make domain FQDN=... [REMOVE=1]` | Add or remove a public domain. |
| `make dev` / `make dev-off` | Toggle `HUB_DEV` and restart to enable/disable Vite. |
| `make clean` | Remove local build output and reports (never `.ddev/.env` or `data/`). |

## Security model

- The web container has no Docker socket, no ddev CLI, no `~/.ddev`, and no
  project directories. A compromised web process cannot execute anything; it
  can only submit the closed agent commands.
- The agent runs as a non-root `hub` user mapped to the host UID/GID, joins the
  Docker socket group, publishes no ports, and carries no routing labels.
- Project names are validated and must exist in the registry. The `ddev-hub`
  project is always refused for actions.
- `HUB_AGENT_ALLOWED_PROJECTS` further restricts start/stop/restart. It is
  mandatory and fixed to `hub-e2e` in development.
- The agent never uses a shell and exposes no arbitrary command or file access.
- Sessions use an HttpOnly, SameSite=Strict cookie; CSRF is enforced with a
  double-submit token on non-GET requests; passwords use argon2id; login
  attempts are rate limited.
- There is no fake mode and no simulated data in the application. Test doubles
  exist only inside test directories.
- CI scans tracked files for real infrastructure identifiers supplied out of
  band through the `FORBIDDEN_PATTERNS` repository variable; the check is
  skipped when that variable is empty.

### Managed projects are trusted

`ddev start` runs the project's own DDEV configuration: `.ddev/config.yaml`
hooks (including `exec-host` and `post-start` commands),
`docker-compose.*.yaml` overrides and `web-build/Dockerfile`. The agent runs
`ddev` with its own privileges — the host UID/GID for host commands and the
Docker socket for compose and build — and Docker socket access is equivalent to
host root. Anyone who can write to a managed project's `.ddev/` directory can
therefore run code whenever any hub user starts that project, including a
Viewer.

Manage only projects you trust, and restrict start/stop/restart to a known set
with `HUB_AGENT_ALLOWED_PROJECTS` (comma-separated, empty allows all; reads stay
available). The full threat model is in
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md#13-managed-project-trust-model).

## Exposure

DDEV Hub is designed to sit behind a VPN or private network. The nginx
allowlist generated from `HUB_ALLOWED_IPS` is the only network-level barrier
between the Internet and the login form: when it is empty, every client that
reaches the public URL can attempt to sign in.

Before exposing the hub on a public FQDN (`ddev hub-domain hub.example.com`),
put it behind a VPN and set `HUB_ALLOWED_IPS` to the VPN or office IP/CIDR
ranges in `.ddev/.env`, then restart:

```bash
HUB_ALLOWED_IPS=10.8.0.0/24,203.0.113.10
```

When `HUB_ALLOWED_IPS` is empty and `HUB_PUBLIC_URL` is not `localhost` or a
`*.ddev.site` domain, the API logs a startup warning and the admin Settings
screen shows an exposure warning. `ddev hub-domain <fqdn>` prints the same
reminder after adding a public domain with no allowlist.

## Development and tests

Run the unit and static checks inside the web container:

```bash
ddev hub-test
```

The command runs ruff (lint and format check), mypy in strict mode, pytest for
the agent and the backend, then frontend lint, typecheck, and vitest. Coverage
is measured with pytest-cov and must stay at or above 70% for `agent/` and
`backend/`:

```bash
ddev exec bash -lc 'cd /var/www/html/agent && /opt/hub-venv/bin/pytest --cov=hub_agent --cov-fail-under=70'
ddev exec bash -lc 'cd /var/www/html/backend && /opt/hub-venv/bin/pytest --cov=hub_web --cov-fail-under=70'
```

Architecture security checks run as part of the test suite and verify that the
web container has no privileged mounts, that the agent has no port or routing
label, and that an unauthenticated agent request returns 401.

End-to-end tests use Playwright inside the web container against the real
stack and only act on `hub-e2e`:

```bash
ddev hub-e2e-setup
ddev hub-e2e
ddev hub-e2e-teardown
```

GitHub Actions runs the same static checks and unit tests on every push and
pull request (see `.github/workflows/ci.yml`). E2E tests are not run in CI.

See [`docs/TESTING.md`](docs/TESTING.md) for the E2E preconditions, the manual
Linux server checklist, and troubleshooting. Read
[`CONTRIBUTING.md`](CONTRIBUTING.md) before opening a pull request.

## Documentation

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — components, trust
  boundaries, module map.
- [`docs/AGENT_API.md`](docs/AGENT_API.md) — closed agent protocol.
- [`docs/API.md`](docs/API.md) — web API, sessions, SSE, errors.
- [`docs/TESTING.md`](docs/TESTING.md) — unit, E2E, and manual tests.
- [`SPECS.md`](SPECS.md) — product scope and normative specifications.
- [`AGENTS.md`](AGENTS.md) — guidance for AI coding agents resuming the project.

## Limitations

- On macOS and WSL2, host metrics are those of the Docker VM, not the physical
  host.
- On macOS, a project started from the hub runs without Mutagen
  (`performance_mode: none`). Linux is unaffected.
- Only projects below `HUB_PROJECTS_ROOT` can be started. Projects outside it
  are shown with the `outside_root` warning and no action buttons.
- The agent remains a privileged component. Its safety relies on the closed
  command list, name validation, the shared token, and the absence of network
  exposure.
- Manual tests still require a real Linux server with wildcard DNS and IP
  filtering; they cannot be replaced by the automated suite.

## Support

DDEV Hub is developed and maintained with the support of
[Adimeo](https://www.adimeo.com), digital transformer.

<p>
  <a href="https://www.adimeo.com">
    <img src="docs/assets/adimeo-logo.png" alt="Adimeo" height="44">
  </a>
</p>

## License

[MIT](LICENSE).
