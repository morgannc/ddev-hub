# DDEV Hub — Architecture

Reference document (English). Identifiers, paths and API names are in English.
This document describes the architecture as actually delivered.

## 1. Overview

The `ddev-hub` DDEV project contains two containers with strictly separate
roles.

```
Browser ──HTTPS──> ddev-router (wildcard) ──> [web] nginx (IP filtering)
                                               ├─ React frontend (web/dist)
                                               └─ FastAPI API + SQLite (127.0.0.1:8088)
                                                      │ HTTP over shared Unix socket + token
                                                      ▼
                                             [hub-agent] (not routed, no port)
                                               ├─ Docker socket
                                               ├─ ddev CLI
                                               ├─ ~/.ddev (read-only) + projects root
                                               └─ host /proc and / (read-only)
```

### 1.1 Trust boundaries

| Component | Exposure | Privileged access | Must never have |
|---|---|---|---|
| `web` | HTTPS router, nginx IP filtering | `hub-socket` volume only | Docker socket, `~/.ddev`, project directories, `ddev` CLI, host `/proc` |
| `hub-agent` | no port, no routing label | Docker socket, `ddev` CLI, `~/.ddev` RO, `HUB_PROJECTS_ROOT` RW, `/host/proc` and `/hostfs` RO | `VIRTUAL_HOST`, `HTTP_EXPOSE`, `HTTPS_EXPOSE`, published port |

### 1.2 Non-negotiable invariants

1. `web` has **no** Docker socket, **no** access to `~/.ddev`, **no** project directory, **no** `ddev` CLI. It cannot execute anything: every state read and every action goes through the agent.
2. `hub-agent` exposes **no** port and **no** routing label. It is reachable only through the Unix socket `/run/hub/agent.sock`.
3. The agent exposes only a **closed list of commands**. Any other route → 404. No arbitrary execution, no exposed file access.
4. Every web → agent request carries `X-Hub-Agent-Token` (32-byte token, `/run/hub/token`, 0600). Otherwise 401.
5. `HUB_AGENT_ALLOWED_PROJECTS` (CSV, empty = all) restricts start/stop/restart actions; reads remain allowed on all projects.
6. Project name validated by `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$` **and** present in the registry. The `ddev-hub` project (or `DDEV_SITENAME`) is always refused for actions.
7. Agent commands via `asyncio.create_subprocess_exec` with an argument list, never a shell, `cwd=approot`.

### 1.3 Managed project trust model

The web/agent split protects the hub's own components, not the projects it
manages. Once a project is managed, its own DDEV configuration is trusted.

Actions are resolved by `validate_action_target` (`agent/hub_agent/security.py`:
name, registry presence, `self`, `outside_root`, action-only allowlist) and then
executed by `ActionRunner` (`agent/hub_agent/ddev_runner.py`) with
`asyncio.create_subprocess_exec`, an argument list, no shell and `cwd=approot`.

`ddev start` (and `restart`) executes configuration owned by the project
directory: `.ddev/config.yaml` hooks (including `exec-host` commands and
`post-start` `exec`), `docker-compose.*.yaml` overrides and
`web-build/Dockerfile`. The hub does not sandbox any of it: `exec-host` hooks run
inside the agent with the host UID/GID and its read-write projects root, while
compose overrides (a `privileged: true` service, a `/` or Docker socket mount)
and the Dockerfile build and run through the Docker daemon reached with the
agent's socket, which is equivalent to host root.

Consequences:

- Anyone who can write to the `.ddev/` directory of a managed project can
  execute code with the agent's host privileges when any authenticated hub user
  triggers an action on it. A Viewer is enough: `projects.control` covers start,
  stop and restart.
- The hub cannot sandbox project hooks. It never inspects or rewrites `.ddev/`.
- Treat the set of managed projects as part of the hub's trusted computing base.
  Do not manage untrusted repositories.

Recommendations:

- Restrict the managed set with `HUB_AGENT_ALLOWED_PROJECTS` (CSV, empty = all).
  The list is action-only: reads, including logs, stay available for every
  in-root project.
- Keep `HUB_ALLOWED_IPS` (or a VPN) in front of the browser UI so that only
  trusted operators can trigger actions.

This is a project-level trust boundary, distinct from the web/agent boundary in
§1.1: `web` remains unprivileged and still cannot execute project configuration.
The exposure comes from the agent running `ddev` by design, not from the web
container.

## 2. Flows

### 2.1 Browser → … → host flow

```
Browser
  │ GET /api/... (hub_session cookie, X-CSRF-Token on non-GET)
  ▼
ddev-router (wildcard TLS)
  ▼
[web] nginx: serves web/dist, proxies /api → 127.0.0.1:8088, IP filtering, X-Real-IP
  ▼
[web] FastAPI hub_web
  ├─ reads: memory (project state, 15 min ring buffers) — no agent call per request
  │     periodic authoritative re-list heals events lost around startup
  └─ actions: job in database → worker → httpx Unix socket transport
       │ POST /v1/projects/{name}/start|stop|restart  (X-Hub-Agent-Token)
       ▼
[hub-agent] FastAPI on /run/hub/agent.sock
  ├─ initial discovery: registry + one Docker listing → skeleton published
  │     then static config, then a describe warm-up (bounded, progressive)
  ├─ name validation + registry + allowed_projects + self
  ├─ asyncio.create_subprocess_exec(["ddev", "start"], cwd=approot)
  ├─ Docker SDK (state/stats/events)
  └─ ddev describe -j, composer.lock, .git/HEAD
       ▼
Docker daemon / ddev CLI / host (via /host/proc, /hostfs)
```

### 2.2 Web → browser real-time flow (SSE)

```
agent GET /v1/events (NDJSON) ──► [web] in-memory cache + ring buffers
                                      │ filters excluded projects + self
                                      ▼
                          GET /api/events (SSE, 15 s heartbeat, Last-Event-ID)
                                      ▼
                          useLiveEvents() → react-query cache → UI
```

Browser events: `project.updated`, `project.added`, `project.removed`, `metrics.host`, `metrics.projects`, `job.updated`, `notification` (key + parameters, never translated text).
Agent events: `project.added`, `project.removed`, `project.updated`, `metrics.host` (2 s), `metrics.projects` (5 s), `heartbeat` (15 s).

SSE authentication: `GET /api/events` goes through `get_current_user` and reads
the `hub_session` cookie. The browser opens the stream with
`new EventSource("/api/events", { withCredentials: true })`. Since GET is a safe
method, no CSRF header is required and the session token is never placed in the
URL. `Last-Event-ID` replays the buffered history; a 15 s `ping` and
`X-Accel-Buffering: no` keep the stream alive through nginx.
Every open stream revalidates the session every 30 s without extending its
expiry and closes when the session is revoked, exceeds the absolute
`HUB_SESSION_MAX_AGE` lifetime, or the user is deleted or deactivated. Touch
writes are throttled to one per session per 60 s, and a stream revalidation
never writes at all. The project log stream and the job log stream follow the
same model (session cookie, no plaintext token, same revalidation).

## 3. Components and tree

```
/.ddev/config.yaml                        # ddev-hub project
/.ddev/.env.example                       # HUB_* (copy to gitignored .ddev/.env)
/.ddev/docker-compose.hub.yaml            # hub-agent service + hub-socket volume
/.ddev/web-build/Dockerfile               # Python API venv, Playwright
/.ddev/nginx_full/nginx-site.conf         # static frontend, /api proxy, SSE, IP
/.ddev/web-entrypoint.d/hub-allowlist.sh  # nginx allow/deny from HUB_ALLOWED_IPS
/.ddev/commands/web/                      # hub-adduser, hub-passwd, hub-users,
                                          # hub-status, hub-build, hub-test, hub-e2e
/.ddev/commands/host/                     # hub-domain, hub-e2e-setup, hub-e2e-teardown
/agent/                                   # Python package hub_agent + Dockerfile
/backend/                                 # Python package hub_web + Alembic
/web/                                     # React + Vite frontend, build web/dist
/web/e2e/                                 # Playwright (admin, smoke, viewer)
/data/                                    # hub.db + jobs/*.log (gitignored)
/docs/                                    # ARCHITECTURE, API, AGENT_API, TESTING
```

| Component | Role | Entry points |
|---|---|---|
| `agent/` | only privileged component: registry, Docker, ddev, stats, events | `agent/hub_agent/main.py`, `agent/Dockerfile` |
| `backend/` | API, auth, jobs, audit, SSE, SQLite | `backend/hub_web/main.py`, `backend/migrations/` |
| `web/` | React UI (Vite + TanStack Router + Tailwind + shadcn) | `web/src/routes/`, `web/src/lib/api.ts`, `web/src/hooks/` |
| `web/e2e/` | Playwright scenarios on `hub-e2e` only | `web/e2e/*.spec.ts` |
| `data/` | persistent state (gitignored) | `data/hub.db`, `data/jobs/<id>.log` |
| `hub-*` commands | operations | `.ddev/commands/{web,host}/` |
| `.ddev/` | DDEV configuration, nginx, compose, env | see tree above |

### 3.1 Agent / backend / frontend separation

- **Agent**: no user authentication, no business data. Only registry, container state, `ddev describe`, CMS/branch versions, sizes, host stats, DDEV actions. Per-project `asyncio` lock for start/stop/restart (409 if busy, 10 min timeout, SIGTERM then SIGKILL after 10 s if the client disconnects).
- **Backend**: users, sessions, CSRF, roles, jobs, audit, settings, project metadata, SSE. Consumes the agent through an httpx transport over a Unix socket. At startup: `GET /v1/projects` then subscribe to `GET /v1/events`, reconnect with backoff. If the agent is down: `GET /api/health` → `{web: ok, agent: down}`.
- **Frontend**: typed client `web/src/lib/api.ts`, `@tanstack/react-query` hooks, `useLiveEvents()`, i18n. Optimistic start/stop UI corrected by SSE. No hard-coded text (except proper/technical nouns).

### 3.2 SQLite storage

- File `data/hub.db` (SQLAlchemy 2 + Alembic).
- Tables: `users`, `sessions`, `jobs`, `settings`, `audit`, `project_meta`.
- `jobs`: `id, type(start|stop|restart), project, status(queued|running|success|failed|cancelled), user_id, created_at, started_at, finished_at, exit_code, log_path`.
- `users`: `id, email (unique), name, password_hash, role(admin|viewer), language(en|fr), active, must_change_password, created_at, last_login_at`.
- `settings`: excluded projects (configuration singleton).
- `audit`: `at, user_id, ip, action, target, result, details(json)`.
- `project_meta`: tags[], owner (PUT `/api/projects/{name}/meta`, admin).
- When web restarts, every `running` job becomes `failed` (reason `interrupted`). Job logs in `data/jobs/<id>.log`.
- Permissions: `data/` and `data/jobs/` are `0700`, while `hub.db`, its `-wal`/`-shm` companions and the job logs are `0600`. They stay owned by the host UID that runs web commands (API, Alembic, `ddev hub-adduser`), so password hashes, sessions and the audit trail are never readable or writable by other local users.

### 3.3 Jobs

Queue persisted in the database, pool of `HUB_JOB_CONCURRENCY` workers, one job per project at a time. The worker calls the agent action, writes each NDJSON line to the log, broadcasts `job.updated` + the `GET /api/jobs/{id}/logs` stream. Admin cancellation: close the agent stream → SIGTERM/SIGKILL.

### 3.4 Web errors and security

- API errors: `{"error": {"code": "string", "message": "string", "params": {}}}` with statuses 400/401/403/404/409/422/429/502/500. `code` = stable key translated on the frontend; `message` = English fallback.
- Sessions: 32-byte token stored **hashed with SHA-256**, `hub_session` cookie HttpOnly, SameSite=Strict, Secure over HTTPS, sliding TTL `HUB_SESSION_TTL` (default 12h) bounded by the absolute `HUB_SESSION_MAX_AGE` (default 7d) measured from `created_at`. A session older than the absolute deadline is rejected even when its sliding expiry is still in the future, and the stored `expires_at` is clamped to `created_at + HUB_SESSION_MAX_AGE`. `last_seen_at` / `expires_at` are refreshed at most once every 60 s per active session, so authenticated reads do not commit to SQLite on every request. nginx forwards the ddev-router's `X-Forwarded-Proto` (`map` to `$hub_fwd_proto`) instead of `$scheme`, so the API sees the real scheme; `HUB_COOKIE_SECURE` overrides the inference, which otherwise derives from an `https://` `HUB_PUBLIC_URL` then the forwarded header.
- Passwords: minimum 12 characters, **argon2id** (argon2-cffi, default parameters at minimum).
- Login timing: every attempt runs one argon2 verification, using a module-level random dummy hash when the account is unknown or inactive, so response time cannot be used to enumerate accounts.
- CSRF: double submit with the `hub_csrf` cookie + `X-CSRF-Token` header on any non-GET request.
- Rate limit: 5 attempts / 15 min per IP + email pair, plus a second limit of 20 attempts / 15 min per IP alone, IP taken from `X-Real-IP` (set by nginx, `real_ip_header X-Forwarded-For`, `real_ip_recursive on`, private Docker ranges). Both counters are incremented atomically under a lock before the password is verified, so parallel requests cannot bypass either limit.
- nginx headers: HSTS if HTTPS, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `X-Frame-Options: DENY`, and a strict CSP with no third-party origins. Geist and Geist Mono are self-hosted from `/fonts/` under the SIL OFL (the license file ships alongside), so Google Fonts is never contacted. `.ddev/web-entrypoint.d/hub-csp.sh` generates `/etc/nginx/hub-csp.conf` at startup: production keeps `connect-src 'self'`, and the Vite HMR websocket origins (`wss://<DDEV_HOSTNAME>:5174`, `ws://localhost:5174`) are injected only when `HUB_DEV=1`.
- Fixed Admin/Viewer RBAC, global (no per-project scope). Roles screen read-only.
- Audit: successful/failed logins, jobs (creation/cancellation), user management, settings, project metadata. CSV export; a text cell starting with `=`, `+`, `-`, `@`, a tab or a carriage return is prefixed with an apostrophe so spreadsheet apps do not execute formula injection.
- `web/src/lib/api.ts` never receives a hashed password or a token. No secrets in logs.

## 4. Runtime constraints

- **macOS**: a project started from the hub runs without Mutagen (`performance_mode: none`). "Host" stats are those of the **Docker VM**, not the Mac. No impact on Linux.
- **Linux server**: primary target; ddev-router wildcard, `ddev hub-domain`, IP filtering, real host paths `/proc` and `/`.
- **WSL2**: stats = Docker VM, like macOS.
- **`outside_root`**: only projects under `HUB_PROJECTS_ROOT` can be started or have their logs read. The others are shown with the `outside_root` warning and **without** action buttons.
- The agent remains a privileged component: its security relies on the closed list, name validation, the token and the absence of network exposure.
- No fake mode in the application; doubles only in test directories.
- No installation on the host; every check goes through `ddev hub-*` or `ddev exec`.

## 5. Module details

### 5.1 Agent (`agent/hub_agent/`)

| Module | Role |
|---|---|
| `registry.py` | Parses `project_list.yaml` (map `name -> {approot, ...}`), watches the file with `watchfiles` and a debounce, and falls back to `ddev list -j` if the registry is unreadable. Validates `outside_root` and exposes a snapshot to the rest of the agent. |
| `docker_state.py` | Correlates DDEV containers (labels `com.ddev.platform`, `com.ddev.site-name`, `com.ddev.approot`, `com.docker.compose.service`) and computes `running`, `stopped`, `degraded`, `starting`, `stopping`, `missing`. |
| `docker_events.py` | Listens to Docker events filtered on the DDEV label and coalesces bursts per site over a ~400 ms quiet window (last event wins), then triggers a state update and a targeted `project.updated`. |
| `metrics.py` | Aggregates stats per container and per project, and reads host metrics via psutil (`PROCFS_PATH=/host/proc`) and `statvfs` on `/hostfs` and the `HUB_DISK_MOUNTS` paths. Running-container stats are collected with a bounded thread pool (default 6 workers), not sequentially. |
| `enrich/__init__.py` | Stable public surface: `EnrichmentService`, `ConfigFields`/`DescribeFields`/`CmsInfo`, parsers, `apply_*` helpers and TTL constants are re-exported unchanged. |
| `enrich/describe.py`, `enrich/service.py` | Out-of-request enrichment: `ddev describe -j` and `.ddev/config.yaml` parsing plus `EnrichmentService` orchestration with the describe and files TTL caches; `include_describe=False` skips the subprocess and reuses cached describe fields or config. |
| `enrich/cms.py`, `enrich/git.py` | CMS versions (`composer.lock`, `wp-includes/version.php`), `.git/HEAD` branch and last commit from the reflog. |
| `enrich/cache.py`, `enrich/common.py`, `enrich/exceptions.py` | `(path, mtime_ns, size)` file signatures and the 600 s files cache, shared parsing helpers and `DescribeError`/`ConfigError`. |
| `sizes.py` | Directory sizes in **pure Python** (`os.scandir`, no `du` or shell), without following symbolic links, with at most `MAX_CONCURRENT_SIZES = 2` concurrent scans and a 30 min TTL. The first tick is delayed by `HUB_STARTUP_SIZES_DELAY` and each tick measures at most `HUB_SIZES_PER_TICK` projects. |
| `state.py` | `AgentState`: project snapshot, event application, registry/Docker/enrichment/sizes merge, per-project lock and publication on the `EventBus`. The skeleton is published before enrichment, which runs with bounded concurrency and publishes one `project.updated` per changed project. |
| `runtime.py` | Lifecycle orchestration: three-phase initial discovery (skeleton, static config, describe warm-up) before the readiness gate, then the registry, metrics, Docker events, enrichment and sizes loops; clean shutdown. |
| `ddev_runner.py` | Runs `ddev start/stop/restart/logs` with `asyncio.create_subprocess_exec`, an argument list, `cwd=approot`, a 10 min timeout, SIGTERM then SIGKILL after 10 s, and an NDJSON `line`/`exit` stream. |
| `security.py` | Shared target validation: `validate_read_target` (logs) and `validate_action_target` (actions) enforce name, registry presence, `ddev-hub`/`DDEV_SITENAME` and `outside_root`; only actions then apply `HUB_AGENT_ALLOWED_PROJECTS`. Also `X-Hub-Agent-Token` verification. |
| `events.py` | Event bus and `GET /v1/events` stream (NDJSON) with heartbeat. |
| `system.py` | ddev/Docker versions, host OS, CPU and total RAM for `GET /v1/system`. |

The server is FastAPI/uvicorn on `/run/hub/agent.sock`, without a published port.
The route list is closed; any other route returns 404.

Log reads (`GET /v1/projects/{name}/logs`) share the action refusals: an invalid or
unknown name is a 404, and the hub itself or an `outside_root` project is a 403. The
`HUB_AGENT_ALLOWED_PROJECTS` allowlist remains action-only and is not applied to reads.

### 5.2 Web backend (`backend/hub_web/`)

| Module | Role |
|---|---|
| `auth.py` | argon2id hashing, password validation, session creation/resolution/revocation (SHA-256 hashed token, sliding TTL), double-submit CSRF. |
| `dependencies.py` | FastAPI dependencies: current user, optional user, `require_admin`, `require_permission`, client IP from `X-Real-IP`, attempt limiter. |
| `state.py` | In-memory project state and metric ring buffers (15 min), agent stream subscription, SSE fan-out and `Last-Event-ID` replay, filtering of excluded projects and `self`. A periodic authoritative re-list (default every 30 s, first one after 1 s when the initial list is empty) heals events lost around startup; cache mutations use a lock plus a revision overlay, and the public API is unchanged. |
| `jobs.py` | Queue persisted in the database, `HUB_JOB_CONCURRENCY` pool, one job per project, writing `data/jobs/<id>.log`, cancellation, recovery of `running` jobs to `failed/interrupted` at startup. |
| `routes/` | `auth`, `users`, `audit`, `jobs`, `projects`, `dashboard`, `settings`, `profile`, `system` and `events`. `projects` also carries the SSE logs and metadata; `system` carries `GET /api/system/info` and the admin OpenAPI. |
| `agent_client.py` | httpx transport over a Unix socket with token, agent error handling (`502` on the web side) and reconnection. |
| `audit.py`, `settings_store.py`, `validation.py`, `db.py`, `models.py`, `errors.py`, `middleware.py` | Audit and CSV export, persisted settings (excluded projects), the single `PROJECT_NAME_RE` shared with the agent (contract-tested), SQLAlchemy/Alembic, error envelope `{"error":{"code","message","params"}}`, security headers and correlation. |

The API applies Alembic migrations at startup of the `api` daemon
(`.ddev/scripts/hub-api-daemon.sh`) before launching uvicorn on
`127.0.0.1:8088`. Project and metric reads are served from memory; only actions
go through a job and then the agent.

### 5.3 Frontend (`web/src/`)

| Element | Role |
|---|---|
| `components/auth-gate.tsx` | Global guard: session loading, redirect to `/login`, block on `/change-password` while `must_change_password` is true. |
| `components/manager/store.tsx` | `useManager` context: user, permissions, language, API mutations, optimistic start/stop state corrected by SSE. |
| `lib/use-live-events.ts` | `EventSource("/api/events", { withCredentials: true })`, targeted invalidation of React Query caches for projects, metrics, dashboard and jobs, and notification handling (key + parameters). |
| `lib/api.ts`, `lib/api-types.ts` | Typed API client, error and CSRF handling. |
| `lib/i18n.ts`, `locales/en.json`, `locales/fr.json` | Translation by stable English keys, synchronized FR/EN dictionaries, dynamic patterns. |
| `routes/` | `/login`, `/change-password`, `/`, `/projects`, `/projects/$name`, `/jobs`, `/admin/users`, `/admin/roles`, `/admin/audit`, `/admin/settings`, `/profile`, `/403`. |
| `components/manager/` | Screens and shared components: shell, dashboard, projects, project detail (Overview, Resources, Logs, Activity), jobs, users, roles, audit, settings, profile, 403 page. |

Admin screens are split into `components/manager/admin/{guard,users,roles,audit}.tsx`; `components/manager/admin.tsx` is a re-export facade.

In development, Vite serves `web/` and proxies `/api` to `127.0.0.1:8088`.
The Vite daemon is active only when `HUB_DEV=1`.

### 5.4 E2E and domain

- The Playwright scenarios are in **`web/e2e/`** (`admin.spec.ts`,
  `smoke.spec.ts`, `viewer.spec.ts`). The `web/playwright.config.ts` configuration
  uses a single worker, Chromium, a 90 s timeout and `baseURL`
  `https://ddev-hub.ddev.site` (overridable with `HUB_E2E_BASE_URL`).
- `ddev hub-e2e` checks the exact line
  `HUB_AGENT_ALLOWED_PROJECTS=hub-e2e`, loads the admin credentials without
  displaying them, proves that another project is refused with `403`, then runs
  Playwright in the web container. `ddev hub-e2e-setup` and
  `ddev hub-e2e-teardown` create and remove `hub-e2e` only.
- `ddev hub-domain` is a host command that validates the FQDN, writes
  `additional_fqdns` into `.ddev/config.local.yaml` via
  `.ddev/scripts/hub-domain.py`, then restarts DDEV if the file changed.
  It never touches `.ddev/.env` and works in non-interactive mode with
  `DDEV_NONINTERACTIVE=true` (wildcard DNS required).

### 5.5 Points of attention

- **SSE**: the browser stream is authenticated by the `hub_session` cookie
  (`EventSource` with `withCredentials`), not by a URL token. GET is exempt from
  CSRF. The agent token remains reserved for the internal Unix socket.
- **Allowlist**: two distinct mechanisms. `HUB_ALLOWED_IPS` feeds the nginx
  `allow/deny` list generated by `.ddev/web-entrypoint.d/hub-allowlist.sh`
  for browser traffic; `HUB_AGENT_ALLOWED_PROJECTS` restricts agent actions.
  Do not confuse the two. When the allowlist is empty and `HUB_PUBLIC_URL`
  resolves to a non-loopback, non-`*.ddev.site` host, the API logs an exposure
  warning at startup, `GET /api/system/info` exposes `exposure_warning`, and
  the admin Settings screen (plus `ddev hub-domain`) repeats the VPN and
  allowlist recommendation.
- **CSP and fonts**: fonts are self-hosted from `web/public/fonts/` (served at
  `/fonts/`, SIL OFL with `LICENSE.txt` alongside) instead of Google Fonts, so
  the CSP references no third-party origins. `.ddev/web-entrypoint.d/hub-csp.sh`
  writes `/etc/nginx/hub-csp.conf`, included by `nginx-site.conf`; it keeps
  `connect-src 'self'` in production and adds the Vite HMR origins
  (`wss://<first DDEV_HOSTNAME>:5174`, `ws://localhost:5174`) only when
  `HUB_DEV=1`.
- **Startup ordering**: the agent publishes a skeleton (registry + one Docker
  container listing, no stats, no describe) and only then marks itself ready, so
  the background loops start after the project list exists. A static-config pass
  and a describe warm-up fill descriptions, URLs and services progressively via
  `project.updated`.
- **Enrichment cache and concurrency**: CMS/git reads are cached per project by a
  `(path, mtime_ns, size)` signature over the relevant files, with a 600 s TTL
  safety net. Enrichment is bounded by `HUB_ENRICH_CONCURRENCY` (default 6), and
  a lightweight pass never wipes previously enriched fields.
- **Docker events**: bursts are coalesced per site over a ~400 ms quiet window
  (last event wins), so a `ddev start` does not trigger a full refresh per
  container event; the refresh can target only the affected project.
- **Sizes**: the agent does not run `du`. `sizes.py` performs a bounded Python
  scan, without a shell, with two concurrent scans and a 30 min TTL. The first
  tick is delayed by `HUB_STARTUP_SIZES_DELAY` (default 60 s) and each 60 s tick
  measures at most `HUB_SIZES_PER_TICK` projects (default 8), so sizes fill in
  progressively on a large host.
- **`hub-domain`**: writes go to the gitignored `.ddev/config.local.yaml` file,
  never to `.ddev/.env` or `config.yaml`.

## 6. Decisions and alternatives

The following structural decisions are settled. They are kept here so the
rationale is not lost.

### 6.1 Strict `web` / `hub-agent` separation

- `web` serves the static frontend, the FastAPI API (`hub_web`) and SQLite with
  no privileged access. `hub-agent` alone carries Docker, the `ddev` CLI,
  read-only `~/.ddev`, the projects root and read-only `/host/proc`, `/hostfs`.
- `hub-agent` exposes no port and no routing label; it is reachable only through
  the Unix socket `/run/hub/agent.sock` shared via the `hub-socket` volume. Every
  `web` → `agent` request carries `X-Hub-Agent-Token`; the agent accepts only a
  closed list of routes.
- **Rejected**: a single container with Docker access (gives the frontend/API
  host-level power), agent exposed over TCP (extra network surface and
  certificate management), WebSocket for real time (the flow is mostly
  server → browser; SSE fits the nginx proxy and `Last-Event-ID` replay).

### 6.2 SQLite and Alembic for web state

- Users, sessions, jobs, audit and settings live in a SQLite file local to
  `web`; the schema is versioned by Alembic and applied at API startup. Project,
  metric and dashboard reads stay in memory; SQLite is not a real-time cache.
- **Rejected**: PostgreSQL or an external database (oversized for a single-node
  DDEV project, contrary to the simple local installation goal).

### 6.3 Frontend stack

- React 19 + TypeScript, Vite 8, TanStack Router and Query, Radix/shadcn and
  Tailwind 4, i18n through `web/src/lib/i18n.ts` and the `locales/{en,fr}.json`
  dictionaries. Audit codes and job types are translated on the client.
- **Rejected**: a home-grown router or SWR (TanStack provides typing, search
  params and cache management without custom code).

### 6.4 Playwright for E2E

- `@playwright/test` runs in the `web` container, Chromium, one worker, bounded
  timeout, browsers installed at image build. Scenarios only act on `hub-e2e`,
  guarded by `HUB_AGENT_ALLOWED_PROJECTS=hub-e2e`.

### 6.5 `uv` at image build time and pinned versions

- `uv` installs a standalone CPython and the Python dependencies into
  `/opt/hub-venv` during the web image build; the agent uses a virtualenv built
  from `agent/requirements.txt`. Nothing is installed on the host and the app
  does not depend on `uv` at runtime. Python and frontend versions are pinned in
  the `requirements.txt`, `package.json`, lockfile and `.ddev/web-build/Dockerfile`.
- Supply chain: the `ddev` binary installed in the privileged agent image is
  checked against the release `checksums.txt` with `sha256sum -c` before
  extraction, so a tampered download fails the build. CI audits `pip` and `npm`
  dependencies, builds the agent image and scans it with Trivy (HIGH/CRITICAL),
  pins GitHub Actions by commit SHA and lets Dependabot propose weekly updates.
- **Rejected**: installing dependencies on the host (not reproducible, contrary
  to "everything goes through DDEV"), floating `latest` versions
  (non-reproducible builds, risk of silent breakage).

### 6.6 Consequences

Reduced attack surface, frontend/API without execution power, reproducible
installation and real time without polling. In exchange: two containers and a
socket volume to maintain, a token generated and protected at each startup,
Alembic migrations that must run before the API, and every privileged action
requiring a closed agent route and a test update. A feature that needs Docker,
`ddev` or a host path belongs in the agent, never in the web backend.

### 6.7 Frontend dependency hygiene

`knip` is a frontend devDependency run as `npm run knip` and in CI (step
"Frontend unused code", after the frontend typecheck) so an unused file or
dependency fails the build before merge. The scaffold's 45 shadcn primitives were
pruned to the 4 reachable from application code (`button`, `dialog`,
`dropdown-menu`, `switch`), removing 41 dead components plus the dead
`use-mobile` hook. This removed the orphan `cmdk`, `vaul`,
`embla-carousel-react`, `react-day-picker`, `react-hook-form`,
`@hookform/resolvers`, `react-resizable-panels`, `zod`, `date-fns`, the unused
`@radix-ui/*` packages, and the now-orphan `@radix-ui/react-label`,
`@radix-ui/react-separator`, `@radix-ui/react-toggle` and
`@radix-ui/react-tooltip`. `web/knip.json` turns off only unused-export/type
noise; the unused-file and unused-dependency checks stay enabled. **Rejected**:
keeping the full scaffold (dead code and dependency weight) and relying on
manual review to catch new unused modules.
