# DDEV Hub - Technical specifications

Normative product reference: behaviour, scope (including out-of-scope items in §1.1), architecture, security and testing requirements.

Conventions: all documentation is in English. Code, identifiers, comments, commit messages, the README, CONTRIBUTING and AGENTS.md are in English too. Only user-facing UI text may be in French or English.

## 1. Goal

DDEV Hub is an open-source web application that installs as a **DDEV project** (`ddev-hub`) on any machine running DDEV (Linux server first, macOS or Windows WSL2 for development). It automatically discovers every DDEV project, shows their state in real time, and lets authenticated users start, stop, restart them and read their logs.

Product name: **DDEV Hub**. Technical name: **ddev-hub** (repository, DDEV project).

### 1.1 Out of scope (v1)

Do not implement these items. If they exist in `web/`, remove them:
- The server identity block in the sidebar ("dev-server-01 / Connected / Linux server").
- The "Database" tab of the project detail: snapshots, restore, database export.
- The "Access" tab of the project detail and any per-project scope for a user.
- The "Scheduled tasks" tab or section of the project detail, the "Scheduled tasks" screen, autostop, the autostop exemption, and any scheduled task (dump, cron, autostop).
- The "project inactive for N days" alert on the dashboard.
- Any role other than Admin and Viewer (no Developer role). No "Manage databases" permission.
- The "Notifications" and "Security" sections of settings. In "Detection": the automatic detection toggle and the custom registry file path (detection is always automatic). Only the excluded projects and the "Rescan" button remain.
- SSO/OIDC ("Sign in with GitLab" button), 2FA, API tokens, and the first-run setup wizard.
- Global power off.
- Any "fake" mode or simulated data in the application.
- The "temp-sandbox" option or element, wherever it appears (full-text search across all of `web/`).
- Email delivery (including invitations).

## 2. Repository entries

| Directory | Contents | Purpose |
|---|---|---|
| `.ddev/` | DDEV project configuration (`ddev-hub`), `hub-*` commands, nginx, agent compose | Runtime infrastructure; nothing installed on the host. |
| `agent/` | `hub-agent` service (Python), the only privileged component | Docker/ddev access, registry, state, metrics, actions. |
| `backend/` | `hub_web` FastAPI API, auth, jobs, audit, SSE, SQLite | Protected HTTP surface, no direct privileged action. |
| `web/` | React + Vite + TanStack Router + Tailwind + shadcn UI | Frontend compiled into `web/dist`, E2E tests in `web/e2e/`. |
| `docs/` | ARCHITECTURE, API, AGENT_API, TESTING | Reference technical documentation. |

## 3. Architecture

The `ddev-hub` DDEV project contains two containers with separate roles.

```
Browser ──HTTPS──> ddev-router (wildcard) ──> [web] nginx (IP filtering)
                                               ├─ React frontend (web/dist)
                                               └─ FastAPI API + SQLite (127.0.0.1:8088)
                                                      │ HTTP over shared Unix socket + token
                                                      ▼
                                             [hub-agent] (not routed, no port)
                                               ├─ Docker socket
                                               ├─ ddev CLI
                                               ├─ ~/.ddev (read-only) and projects root
                                               └─ host /proc and / (read-only)
```

- **web** (exposed): UI, API, database, authentication, jobs, audit. **No access to Docker, ddev, `~/.ddev` or project directories.** It cannot execute anything itself and goes through the agent for every state read and every action.
- **hub-agent** (internal): the only privileged component. It exposes only a closed list of commands (section 5) over a Unix socket. If web is compromised, the attacker can only start or stop known projects.

## 4. Target tree

```
/.ddev/config.yaml                   # ddev-hub project
/.ddev/.env.example                  # HUB_* variables (copied to .ddev/.env, gitignored)
/.ddev/docker-compose.hub.yaml       # hub-agent service + shared hub-socket volume
/.ddev/web-build/Dockerfile          # Python (web API venv), Playwright dependencies
/.ddev/nginx_full/nginx-site.conf    # static frontend, /api proxy, SSE, IP filtering
/.ddev/web-entrypoint.d/hub-allowlist.sh  # generates the nginx IP allowlist
/.ddev/commands/web/                 # hub-adduser, hub-passwd, hub-users, hub-status, hub-build, hub-test, hub-e2e
/.ddev/commands/host/                # hub-domain, hub-e2e-setup, hub-e2e-teardown
/agent/                              # Python package hub_agent + agent Dockerfile
/backend/                            # Python package hub_web (FastAPI API) + Alembic migrations
/web/                                # React frontend (Vite + TanStack Router), compiled into web/dist
/web/e2e/                            # Playwright scenarios
/data/                               # SQLite database and job logs (gitignored)
/docs/                               # ARCHITECTURE.md, API.md, AGENT_API.md, TESTING.md
```

## 5. hub-agent

### 5.1 Container

- `hub-agent` service declared in `.ddev/docker-compose.hub.yaml`, built from `agent/Dockerfile`: Python 3.12 slim, Docker client, ddev CLI (version pinned by `ARG`).
- Project labels `com.ddev.site-name` and `com.ddev.approot`, so that ddev manages it with the rest of the project. **No** `VIRTUAL_HOST`, `HTTP_EXPOSE`, `HTTPS_EXPOSE` or published port: the router cannot reach it.
- ddev refuses to run as root: the entrypoint starts as root, detects the Docker socket GID, creates a `hub` user with the host UID/GID (`DDEV_UID`/`DDEV_GID`), adds it to that group, then switches to it (`setpriv` or `gosu`).
- Mounts:
    - `/var/run/docker.sock`
    - `${HOME}/.ddev` read-only on `/mnt/ddev-host-config`, copied into a working HOME at startup (`global_config.yaml`, `project_list.yaml`, `bin/`), with `performance_mode` forced to `none`.
    - `${HUB_PROJECTS_ROOT}` at the same path as on the host (read-write, required by `ddev start`).
    - Host `/proc` read-only on `/host/proc`, host `/` read-only on `/hostfs`.
    - Named volume `hub-socket` on `/run/hub` (shared with web).
- The watched registry is the read-only host copy (`/mnt/ddev-host-config/project_list.yaml`), not the working copy, so projects added on the host are visible.

### 5.2 Protocol

- FastAPI/uvicorn server on the Unix socket `/run/hub/agent.sock`.
- Random 32-byte token generated on first startup in `/run/hub/token` (mode 0600, owner = host UID, identical in web). Every request must carry `X-Hub-Agent-Token`, otherwise 401.
- Streams are NDJSON (one JSON line per event). Full specification in `docs/AGENT_API.md`.

```
GET  /v1/health
GET  /v1/system                          ddev, Docker, host OS, CPU, total RAM versions
GET  /v1/projects                        full state of all projects (agent cache)
GET  /v1/projects/{name}
POST /v1/projects/{name}/start           NDJSON stream {type: line|exit, ...} until the end
POST /v1/projects/{name}/stop            same
POST /v1/projects/{name}/restart         same
GET  /v1/projects/{name}/logs?service=web&tail=200   NDJSON stream (follow)
GET  /v1/events                          NDJSON stream: project.added, project.removed,
                                         project.updated, metrics.host (2 s),
                                         metrics.projects (5 s), heartbeat (15 s)
POST /v1/rescan
```

### 5.3 Agent security rules

- Closed list: any unlisted route returns 404. No arbitrary command execution, no exposed file access.
- Project name validated by the regex `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$` **and** present in the current registry, otherwise 404.
- The `ddev-hub` project (or `DDEV_SITENAME`) is always refused for actions and log reads (403).
- `HUB_AGENT_ALLOWED_PROJECTS` (comma-separated list, empty = all): when set, start/stop/restart actions are accepted only for these projects (403 otherwise). Reads remain possible on all projects: the allowlist is not applied to reads, and log reads still refuse the `self` and `outside_root` targets.
- Commands executed with `asyncio.create_subprocess_exec` and an argument list, never through a shell, with `cwd=approot`.
- Only one start/stop/restart order at a time per project (409 if busy). 10 min timeout.
- If the client closes the connection during an action, the agent sends SIGTERM then SIGKILL after 10 s.
- `ddev logs` is started with a validated `-s <service>` (regex `^[a-z0-9_-]+$`) and `--tail` capped at 1000.

### 5.4 Discovery and state (inside the agent)

1. **Registry**: parse `project_list.yaml` (map `name -> {approot, ...}`, unknown fields tolerated) and watch it (`watchfiles`, 500 ms debounce). Fallback: `ddev list -j` every 60 s if the file is unreadable.
2. **Docker correlation**: containers with the `com.ddev.platform=ddev` label are matched via `com.ddev.site-name` and `com.ddev.approot`, and the service via `com.docker.compose.service`.
3. **Status**: all containers running = `running`, none = `stopped`, partial or unhealthy = `degraded`, action in progress = `starting`/`stopping`, missing approot = `missing`.
4. **Docker events** (filter `label=com.ddev.platform=ddev`, container start/stop/die/health_status/destroy): bursts are coalesced per site and dispatched at most once per site per ~400 ms quiet window (last event wins), so a `ddev start` triggers one refresh per site instead of one per container event. The affected project is then updated and `project.updated` published; when the event identifies a site, only that project is enriched.
5. **Stats**: per container via the Docker API, aggregated per project (CPU %, memory MB). Docker stats are never collected in the initial discovery pass; running-container stats are read with a bounded thread pool (default 6 workers) instead of sequentially. Host via psutil with `PROCFS_PATH=/host/proc` (CPU %, RAM, load) and `statvfs` on `/hostfs` + paths from `HUB_DISK_MOUNTS`.
6. **Enrichment** in the background, never while handling a request, in three startup phases:
    - **Skeleton pass**: after the registry refresh, one Docker container listing publishes every project immediately, without Docker stats or `ddev describe`. Readiness is set here, so the background loops only start afterwards and descriptions and URLs fill in progressively.
    - **Static-config pass**: `.ddev/config.yaml` plus cached CMS/git information is applied without spawning `ddev describe`; cached describe fields are reused when available.
    - **Describe warm pass**: running projects are described to fill URLs, services, ports, PHP, web server, database and Mailpit.

   Enrichment is concurrent and bounded: selected projects pass through `asyncio.Semaphore(HUB_ENRICH_CONCURRENCY, default 6, clamped 1..16)` and one `project.updated` is published per changed project. The admin rescan uses a lightweight pass (`include_enrichment=False`, no Docker stats) that never wipes previously enriched fields; a Docker event may target only the affected project.
    - `ddev describe -j` runs on the 60 s loop with a 600 s per-project TTL and is forced on discovery and on every status change (URLs, services, ports, PHP, web server, database, Mailpit).
    - `.ddev/config.yaml` for static information about stopped projects.
    - CMS version: `composer.lock` (`drupal/core`, `drupal/core-recommended`, `laravel/framework`), `wp-includes/version.php`.
    - Git branch and last commit: read from the resolved `.git/HEAD` and `.git/logs/HEAD`.
    - Filesystem cache: CMS/git reads are cached per project by a signature of `(path, mtime_ns, size)` over `composer.lock`, `wp-includes/version.php` (approot and docroot) and the resolved `.git` `HEAD` and `logs/HEAD`, with a 600 s TTL safety net; `refresh_files=True` bypasses the cache.
    - Disk size: the first sizes tick is delayed by `HUB_STARTUP_SIZES_DELAY` (default 60 s); each 60 s tick measures at most `HUB_SIZES_PER_TICK` projects (default 8) with the existing 2 concurrent walks and 1800 s TTL, so sizes fill in progressively.
7. The `ddev-hub` project itself is marked `self: true` (web hides it).

## 6. Web container

### 6.1 DDEV configuration

- `.ddev/config.yaml`: `name: ddev-hub`, `type: php`, `webserver_type: nginx-fpm`, `docroot: web/dist`, `nodejs_version: "22"`, `omit_containers: [db]`, `performance_mode: none`.
- `web_extra_daemons`: `api` (uvicorn `hub_web.main:app` on `127.0.0.1:8088`, Python venv installed by `web-build/Dockerfile`). In development (`HUB_DEV=1`), a second `vite` daemon on `0.0.0.0:5173`, exposed by `web_extra_exposed_ports` on `https://ddev-hub.ddev.site:5174`.
- `post-start` hook: if `web/dist/index.html` is missing, build the frontend.
- Web container mounts: only the `hub-socket` volume on `/run/hub`. No other specific mount.
- Public domain: host command `ddev hub-domain hub.example.com` which writes `additional_fqdns` into `.ddev/config.local.yaml` (gitignored) and then requests a `ddev restart`. The certificate is the one the ddev-router already serves for the machine's other projects (wildcard, ddev Let's Encrypt or custom certificate), with no specific Traefik configuration.

### 6.2 nginx and IP filtering

- `.ddev/nginx_full/nginx-site.conf` (without the `#ddev-generated` line): serves `web/dist` with an SPA fallback to `index.html`, proxies `/api` to `127.0.0.1:8088`. For SSE routes: `proxy_buffering off`, `proxy_read_timeout 1h`.
- Real client IP: `real_ip_header X-Forwarded-For`, `real_ip_recursive on`, `set_real_ip_from` on private Docker ranges (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16). nginx forwards `X-Real-IP` to the API.
- `HUB_ALLOWED_IPS` (comma-separated IPs or CIDRs): the `.ddev/web-entrypoint.d/hub-allowlist.sh` script generates `/etc/nginx/hub-allowlist.conf` at startup (`allow ...;` then `deny all;`). Empty variable = no filtering, and the API exposes `security.ip_filter_enabled=false` so that a warning banner is shown to admins. When the allowlist is empty and `HUB_PUBLIC_URL` is neither loopback nor a `*.ddev.site` domain, the API logs an explicit exposure warning at startup and `GET /api/system/info` returns `exposure_warning=true`; `ddev hub-domain` also reminds the operator. A VPN plus a non-empty `HUB_ALLOWED_IPS` is the recommended deployment.
- Headers: HSTS (if HTTPS), `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `X-Frame-Options: DENY`, and a strict CSP with no third-party origins. Geist and Geist Mono are self-hosted from `/fonts/` (SIL OFL, license file alongside), so `fonts.googleapis.com`/`fonts.gstatic.com` are not needed. `.ddev/web-entrypoint.d/hub-csp.sh` generates `/etc/nginx/hub-csp.conf` at startup: `connect-src 'self'` in production, with the Vite HMR websocket origins added only when `HUB_DEV=1`.

### 6.3 Environment variables (`.ddev/.env`, template `.ddev/.env.example`)

| Variable | Default | Purpose |
|---|---|---|
| `HUB_PROJECTS_ROOT` | `/home` | Root containing DDEV projects, mounted into the agent |
| `HUB_ALLOWED_IPS` | empty | IPs/CIDRs allowed by nginx |
| `HUB_DISK_MOUNTS` | `/` | Host paths to monitor (`path` or `path:Label`) |
| `HUB_AGENT_ALLOWED_PROJECTS` | empty | Restricts agent actions (used in development and E2E) |
| `HUB_JOB_CONCURRENCY` | `2` | Number of concurrent jobs |
| `HUB_ENRICH_CONCURRENCY` | `6` | Concurrent project enrichments in the agent (clamped 1..16) |
| `HUB_STARTUP_SIZES_DELAY` | `60` | Delay in seconds before the first directory-size tick |
| `HUB_SIZES_PER_TICK` | `8` | Maximum projects measured per 60 s sizes tick |
| `HUB_SESSION_TTL` | `12h` | Sliding session duration |
| `HUB_SESSION_MAX_AGE` | `7d` | Absolute session lifetime from `created_at` (not sliding) |
| `HUB_DEFAULT_LANGUAGE` | `en` | Default language (`en` or `fr`) |
| `HUB_COOKIE_SECURE` | unset | Forces the auth cookie `Secure` flag (`1/0`, `true/false`); unset infers it from `HUB_PUBLIC_URL` (`https://`) then `X-Forwarded-Proto` |
| `HUB_DEV` | `0` | Enables the Vite daemon |

Users and functional settings live in the database, never in `.env`.

## 7. Web backend (API)

### 7.1 Stack (fixed)

Python 3.12, FastAPI, uvicorn, SQLAlchemy 2, Alembic, SQLite (`data/hub.db`), pydantic-settings, argon2-cffi, httpx (Unix socket transport to the agent), sse-starlette. Tests: pytest, pytest-asyncio, respx or simulated httpx transport. Quality: ruff (lint + format), mypy strict on `backend/` and `agent/`. Agent: FastAPI, uvicorn, docker (Python SDK), psutil, PyYAML, watchfiles. Versions pinned in `requirements.txt` per component.

### 7.2 State and real time

- At startup, web reads `GET /v1/projects` then subscribes to `GET /v1/events`. It keeps project state and metric ring buffers in memory (15 min retention). Automatic reconnection to the agent with backoff. If the agent is unreachable, `GET /api/health` returns `agent: down` and the dashboard shows an alert.
- The projects and metrics GET endpoints are served from memory, without calling the agent.
- The browser receives updates over SSE on `GET /api/events` (15 s heartbeat, `Last-Event-ID`): `project.updated`, `project.added`, `project.removed`, `metrics.host`, `metrics.projects`, `job.updated`, `notification` (message key + parameters, never translated text).
- Excluded projects (settings) and the `self` project are filtered before broadcast.

### 7.3 Jobs

- `jobs` table: `id, type(start|stop|restart), project, status(queued|running|success|failed|cancelled), user_id, created_at, started_at, finished_at, exit_code, log_path`.
- In-memory queue persisted in the database, pool of `HUB_JOB_CONCURRENCY` workers, one job per project at a time (subsequent ones wait).
- The worker calls the agent action, writes each line to `data/jobs/<id>.log` and broadcasts progress (`job.updated`, stream `GET /api/jobs/{id}/logs`).
- Cancellation (admin): the worker closes the agent stream, which kills the process.
- When web restarts, `running` jobs become `failed` with the reason `interrupted`.

### 7.4 Authentication, users, permissions

- Database accounts: `id, email (unique), name, password_hash, role(admin|viewer), language(en|fr), active, must_change_password, created_at, last_login_at`.
- First admin and command-line management through ddev commands (no web wizard): `ddev hub-adduser <email> [--admin]` (password requested interactively), `ddev hub-passwd <email>`, `ddev hub-users` (list, `--disable <email>`). As long as no admin exists, the login page shows a translated message indicating the command to run.
- User creation from the UI (admin): a temporary password is generated and shown only once, `must_change_password=true`. Same principle for reset. No email is sent.
- At login, if `must_change_password` is true, the user is redirected to the password change screen before any other screen.
- Passwords: minimum 12 characters, argon2id (argon2-cffi default parameters at minimum).
- Sessions: random 32-byte token stored hashed (SHA-256), `hub_session` cookie HttpOnly, SameSite=Strict, Secure over HTTPS, sliding `HUB_SESSION_TTL` duration capped by an absolute `HUB_SESSION_MAX_AGE` measured from `created_at`. The stored sliding expiry never exceeds `created_at + HUB_SESSION_MAX_AGE`, and an older session is rejected even if its expiry is still in the future. `last_seen_at` / `expires_at` are written at most once every 60 s per active session, so authenticated reads no longer commit on every request. Every open SSE stream revalidates the session every 30 s without extending it and closes on revocation or deactivation.
- CSRF: double submit (`hub_csrf` cookie + `X-CSRF-Token` header) on any request other than GET.
- Attempt limiting: 5 per 15 min per IP + email pair, plus a second limit of 20 per 15 min per IP alone (IP taken from `X-Real-IP`). Attempts are counted atomically before the password is verified, so parallel requests cannot bypass either limit. Login always runs one argon2 verification (dummy hash for unknown/inactive accounts) so timing does not enumerate accounts.
- Fixed, global roles:

| Permission | Admin | Viewer |
|---|---|---|
| projects.view (list, detail, metrics, activity) | yes | yes |
| projects.logs | yes | yes |
| projects.control (start/stop/restart, bulk actions) | yes | yes |
| projects.meta (tags, owner) | yes | no |
| jobs.view | yes | yes |
| jobs.cancel | yes | no |
| users.manage | yes | no |
| settings.manage | yes | no |
| audit.view | yes | no |

- The Roles screen displays this matrix read-only.
- Audit log: logins (successful and failed), job creation and cancellation, user management, settings, project metadata. Fields: `at, user_id, ip, action, target, result, details(json)`. CSV export; text cells starting with `=`, `+`, `-`, `@`, a tab or a carriage return are prefixed with an apostrophe to prevent formula injection.

### 7.5 HTTP API (JSON, `/api` prefix)

To be documented in `docs/API.md`, with the FastAPI OpenAPI exposed on `/api/openapi.json` (disabled for non-admins).

```
GET    /api/health                        {web: ok, agent: ok|down}
POST   /api/auth/login                    POST /api/auth/logout
GET    /api/auth/me                       (user, role, permissions, must_change_password, has_admin)
GET    /api/events                        (SSE)

GET    /api/dashboard                     (KPIs, alerts, recent activity, running jobs)
GET    /api/metrics/host?range=15m
GET    /api/projects?status=&type=&php=&tag=&owner=&q=&sort=
GET    /api/projects/{name}
GET    /api/projects/{name}/metrics?range=15m
POST   /api/projects/{name}/actions       {action: start|stop|restart}
POST   /api/projects/bulk                 {action, projects[]}
GET    /api/projects/{name}/logs?service=web   (SSE, proxied from the agent)
PUT    /api/projects/{name}/meta          {tags[], owner}
GET    /api/projects/{name}/activity
POST   /api/discovery/rescan              (admin)

GET    /api/jobs?status=&project=         GET /api/jobs/{id}
GET    /api/jobs/{id}/logs                (SSE)
POST   /api/jobs/{id}/cancel              (admin)

GET    /api/users         POST            PUT /api/users/{id}   DELETE /api/users/{id}
POST   /api/users/{id}/reset-password    POST /api/users/{id}/revoke-sessions
GET    /api/roles
GET    /api/audit?from=&to=&user=&action=   GET /api/audit/export.csv

GET    /api/settings      PUT /api/settings     {excluded_projects[]}
GET    /api/profile       PUT /api/profile      {name, language}
POST   /api/profile/password                    {current_password, new_password}
GET    /api/system/info                   (ddev/Docker/hub versions, agent, ip_filter_enabled, public URL)
```

Errors: `{"error": {"code": "string", "message": "string", "params": {}}}` with the correct HTTP status (400, 401, 403, 404, 409 project busy, 422 validation, 429, 502 agent unreachable, 500). `code` is a stable key translated by the frontend; `message` is an English fallback.

## 8. Frontend

- Screens: Login, Mandatory password change, Dashboard, Projects, Project detail (Overview, Resources, Logs, Activity), Jobs, Users, Roles (read-only), Audit, Settings (Excluded projects + Rescan; read-only System), Profile (name, language, password), 403 page.
- Dashboard: KPIs (running/total projects, CPU, RAM, disks, containers), live host charts, most resource-hungry projects, recent activity, running jobs, alerts (disk > 85 %, `degraded` or `missing` project, agent unreachable, IP filtering disabled for admins).
- Typed API client in `web/src/lib/api.ts`, `@tanstack/react-query` hooks in `web/src/hooks/`, a `useLiveEvents()` hook that updates the cache.
- No role selector: the UI adapts to `GET /api/auth/me`: the Viewer sees non-admin pages and can start, stop and restart (single and bulk). Buttons hidden for them: tag/owner editing, job cancellation. Admin pages redirect to 403.
- Authentication guard on all routes, optimistic UI for start/stop then update via SSE.
- In development, Vite proxies `/api` to `127.0.0.1:8088`.

### 8.1 Internationalisation (FR / EN)

- Every visible text goes through i18n (`react-i18next` + `i18next-browser-languagedetector`). No hard-coded text in `web/src/pages` and `web/src/components` (lint rule or test), except proper nouns and technical values.
- Files `web/src/locales/en.json` and `fr.json`, same keys, grouped by screen. A test fails if a key is missing from either file.
- FR/EN selector in the top bar and in the profile. Resolution order: profile language, localStorage, browser, `HUB_DEFAULT_LANGUAGE`. Changing language while signed in calls `PUT /api/profile`.
- Dates, numbers, sizes and durations formatted with `Intl`. The backend never returns translated text (error codes, notification keys and audit action keys translated on the client).

## 9. Tests

No fake mode in the application. Test doubles exist only in test directories.

- **Unit tests** (`ddev hub-test`):
    - Agent: registry parsing, describe parsing, CMS versions (fixtures in `agent/tests/fixtures/`), status computation, name validation, closed list, `ddev-hub` refusal, `HUB_AGENT_ALLOWED_PROJECTS`, mandatory token, per-project lock. ddev runner and Docker client replaced by doubles.
    - Web: each endpoint (nominal case, 401, 403 Viewer on admin actions, 422, 429), CSRF, sessions, `must_change_password`, job queue (concurrency, one job per project, cancellation, recovery after restart), excluded project filtering. Agent replaced by a simulated httpx transport.
    - Front: vitest on the main hooks and components, i18n key synchronization test.
    - Minimum coverage: 70 % on `agent/` and `backend/`.
- **Architecture security tests** (in `ddev hub-test`, run inside the containers): the web container has no `/var/run/docker.sock` and no `/mnt/ddev-host-config`; the agent has no exposed port and no routing label; a request to the agent without a token returns 401.
- **E2E** (`ddev hub-e2e`): Playwright run inside the web container against the real stack (nginx + API + agent + real Docker). It acts **only** on the `hub-e2e` test project:
    - `ddev hub-e2e-setup` (host command) creates `${HUB_PROJECTS_ROOT}/hub-e2e` (minimal PHP project with an `index.php`) and runs `ddev config`.
    - `ddev hub-e2e-teardown` (host command) runs `ddev delete -Oy hub-e2e` and removes the directory.
    - During E2E, `HUB_AGENT_ALLOWED_PROJECTS=hub-e2e`.
    - Scenarios: login, mandatory password change, dashboard updating live, `hub-e2e` discovery, start/stop/restart of `hub-e2e` with job logs, web service logs, creating a Viewer and checking their rights (actions allowed, no tags or cancellation, 403 on admin pages and API), excluding then re-including a project, visible entry in the audit log, refusal of an action on a project outside the allowed list, FR/EN language switch on every screen.
- **Manual tests** (`docs/TESTING.md`, to be run by a human): installation on the Linux server with the wildcard, `ddev hub-domain`, effective IP filtering (403 from a non-allowed IP), real projects visible, start/stop of a real project, host stats consistent with `htop`/`df`, installation on macOS.

## 10. Installation and documentation

```bash
git clone <repo> ddev-hub && cd ddev-hub
cp .ddev/.env.example .ddev/.env     # HUB_PROJECTS_ROOT, HUB_ALLOWED_IPS, HUB_DISK_MOUNTS
ddev start
ddev hub-adduser admin@example.com --admin
ddev hub-domain hub.example.com && ddev restart   # server only
```

- Commands: `hub-adduser`, `hub-passwd`, `hub-users`, `hub-status` (web state, agent state, version, IP filtering), `hub-build` (frontend build), `hub-test`, `hub-e2e`, `hub-domain`, `hub-e2e-setup`, `hub-e2e-teardown`.
- README in English: overview, prerequisites (DDEV 1.24+), installation, domain exposure, IP filtering and VPN recommendation, security model (web without Docker, agent with a closed list), known limitations, development. MIT license. `CONTRIBUTING.md`.
- `docs/`: ARCHITECTURE (including decisions and alternatives, §6), API, AGENT_API, TESTING.
- GitHub Actions CI: ruff, mypy, pytest (unit tests, without Docker), frontend lint/typecheck/vitest/build. No E2E in CI. The `ddev` binary in the agent image is verified with `sha256sum -c` against the release `checksums.txt`; CI runs `pip-audit` on both `requirements.txt`, `npm audit --omit=dev --audit-level=high`, builds `agent/Dockerfile` and scans it with Trivy (HIGH/CRITICAL). Actions are pinned by commit SHA and Dependabot covers pip, npm, github-actions and docker.

## 11. Known limitations (to be documented)

- On macOS, a project started from the hub runs without Mutagen (`performance_mode: none`). No impact on Linux.
- On macOS and WSL2, "host" stats are those of the Docker VM.
- Only projects located under `HUB_PROJECTS_ROOT` can be started from the hub. The others are shown with the `outside_root` warning and without action buttons.
- The agent remains a privileged component: its security relies on the closed command list, name validation and the absence of network exposure.
- Project-owned `.ddev` configuration (`exec-host` hooks, `docker-compose.*.yaml` overrides, `web-build/Dockerfile`) is executed by `ddev start` with the agent's privileges (host UID/GID and Docker socket). Only trusted projects must be managed; restrict the set with `HUB_AGENT_ALLOWED_PROJECTS`.

## 12. Non-functional requirements

- API p95 under 100 ms for reads (served from memory).
- Reasonable idle footprint: less than 150 MB of combined RSS (web + agent) and less than 2 % CPU with 50 projects.
- No secrets in logs. Passwords, hashes and tokens never returned by the API.
- Clean shutdown of web and the agent (streams closed, in-flight jobs marked).

## 13. Definition of done

1. `ddev hub-test` passes (ruff, mypy, pytest, frontend lint/typecheck/vitest, architecture security tests) without warnings, and minimum coverage is reached.
2. `ddev hub-build` produces `web/dist` and the UI is served on `https://ddev-hub.ddev.site`.
3. `ddev hub-e2e-setup && ddev hub-e2e && ddev hub-e2e-teardown` passes.
4. Every screen in section 8 is wired to the real API, and no item from section 1.1 exists in `web/`.
5. README, CONTRIBUTING, `docs/ARCHITECTURE.md`, `docs/API.md`, `docs/AGENT_API.md`, `docs/TESTING.md` are up to date. `en.json` and `fr.json` are complete and in sync.
6. The manual tests in section 9 are listed in `docs/TESTING.md` for human validation.
