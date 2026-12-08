# DDEV Hub — Agent API (hub-agent)

Version: **1.0** — 2026-12-01
Scope: protocol exposed by the `hub-agent` container (SPECS §5.2, §5.3, §5.4).
Source: `SPECS.md` §3, §5, §9, §11 and the code in `agent/hub_agent/*.py`.

The agent is the **only privileged component** of DDEV Hub. It exposes no network route: it
listens on a Unix socket shared with the `web` container. The web can therefore read host state
and trigger actions **only** through this closed list of ten authenticated routes.

---

## 1. Transport

| Element | Value |
|---|---|
| Server | FastAPI / uvicorn, **single worker** (`--workers 1`, `--uds`) |
| Socket | `/run/hub/agent.sock` (named volume `hub-socket`, mounted in `web` and `hub-agent`) |
| Token | `/run/hub/token` |
| Header | `X-Hub-Agent-Token` |
| Network port | **none**: no `EXPOSE`, no `VIRTUAL_HOST`, no `HTTP_EXPOSE`/`HTTPS_EXPOSE`, no routing label |
| OpenAPI documentation | disabled (`openapi_url=None`, `docs_url=None`, `redoc_url=None`) |

### 1.1 Token

- Generated on the agent's first startup: **32 random bytes** (`/dev/urandom`) encoded as
  hexadecimal, i.e. 64 ASCII characters, in `/run/hub/token`.
- Mode **0600**, owner = host UID (`DDEV_UID`), group = host GID (`DDEV_GID`).
  The same file is visible to `web` through the shared volume.
- **Re-read on every request**: rotating the file is taken into account without a restart.
  A missing, empty, unreadable or non-ASCII file is treated as "no token" → everything is refused.
- Constant-time comparison (`secrets.compare_digest`). Missing, empty or different header → **401**.
- The token is **never** logged or returned by a route. Never write a real token into
  a file, a ticket, a log or documentation.
- Every request, including `GET /v1/health`, requires the token.

### 1.2 No network exposure

The agent is declared as a DDEV service with `x-ddev: omit-ddev-labels: true` and carries only the
`com.ddev.site-name` and `com.ddev.approot` labels. It is not reachable through the `ddev-router`.
The only access path is the Unix socket, reserved for processes of the `hub-socket` volume.

---

## 2. Closed list and errors

### 2.1 Closed list

- Only the **ten paths** in §3 exist. Any other path returns **404** with
  `{"error":{"code":"agent.not_found","message":"not found"}}`.
- Each listed path requires the token, regardless of the verb.
- An unsupported method on a listed path is rejected by FastAPI/Starlette (405); it never
  triggers business processing.
- No arbitrary execution route, no file access, no administration route.

### 2.2 Error envelope

All errors handled by the agent use the stable envelope:

```json
{"error": {"code": "<stable code>", "message": "<message>"}}
```

Stable codes:

| Code | HTTP | Meaning |
|---|---|---|
| `agent.unauthorized` | 401 | Missing, empty, unreadable or incorrect token |
| `agent.not_found` | 404 | Unknown path, missing read-only project (`GET /v1/projects/{name}`), unknown action |
| `agent.project_not_found` | 404 | Invalid target or target absent from the current registry (actions and logs) |
| `agent.project_forbidden` | 403 | Refused target: `self` project or `outside_root` (actions and logs), or outside `HUB_AGENT_ALLOWED_PROJECTS` (actions only) |
| `agent.project_busy` | 409 | An action is already in progress for this project |

Special case: query parameter validation errors (`Query`) are emitted by
FastAPI in the standard `{"detail":[{"type","loc","msg","input"}]}` format with status **422**.
They concern only `GET /v1/projects/{name}/logs` (missing `service`, `tail` out of bounds).

Examples:

```json
{"error": {"code": "agent.unauthorized", "message": "unauthorized"}}
{"error": {"code": "agent.not_found", "message": "not found"}}
{"error": {"code": "agent.project_not_found", "message": "project not found"}}
{"error": {"code": "agent.project_forbidden", "message": "project forbidden"}}
{"error": {"code": "agent.project_busy", "message": "project busy"}}
```

Action evaluation order: **token** → **name + registry presence** (404) → **self /
`outside_root` / allowlist** (403) → **project lock reservation** (409) → stream start.

Read evaluation order (`GET /v1/projects/{name}/logs`): **token** → **query
parameters** (422) → **name + registry presence** (404) → **self / `outside_root`**
(403) → stream start. The allowlist is **not** applied to reads.

---

## 3. The ten routes

| # | Method | Path | Auth | 200 response | Errors |
|---|---|---|---|---|---|
| 1 | `GET` | `/v1/health` | token | `{"status":"ok","name":"hub-agent"}` | 401 |
| 2 | `GET` | `/v1/system` | token | `SystemInfo` | 401 |
| 3 | `GET` | `/v1/projects` | token | `{"projects":[ProjectState, …]}` sorted by name, `self` included | 401 |
| 4 | `GET` | `/v1/projects/{name}` | token | `ProjectState` (including `self`) | 401, 404 `agent.not_found` |
| 5 | `POST` | `/v1/projects/{name}/start` | token | NDJSON stream | 401, 404 `agent.project_not_found`, 403 `agent.project_forbidden`, 409 `agent.project_busy` |
| 6 | `POST` | `/v1/projects/{name}/stop` | token | NDJSON stream | same as 5 |
| 7 | `POST` | `/v1/projects/{name}/restart` | token | NDJSON stream | same as 5 |
| 8 | `GET` | `/v1/projects/{name}/logs?service=web&tail=200` | token | NDJSON follow stream | 401, 404 `agent.project_not_found`, 403 `agent.project_forbidden`, 422 |
| 9 | `GET` | `/v1/events` | token | NDJSON event stream | 401 |
| 10 | `POST` | `/v1/rescan` | token | `{"status":"ok","count":<int>}` | 401 |

Canonical list (exact method and path):

```
GET /v1/health
GET /v1/system
GET /v1/projects
GET /v1/projects/{name}
POST /v1/projects/{name}/start
POST /v1/projects/{name}/stop
POST /v1/projects/{name}/restart
GET /v1/projects/{name}/logs
GET /v1/events
POST /v1/rescan
```

Notes:

- `GET /v1/projects/{name}`: an invalid name (`^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$`) or one absent
  from the cache returns `agent.not_found` (404).
- `POST /v1/projects/{name}/start|stop|restart`: validation errors occur **before**
  the stream opens, therefore with a real HTTP status and a real JSON envelope.
- `GET /v1/projects/{name}/logs`: the same name/registry/`self`/`outside_root` refusals
  as actions apply (404 for an invalid or unknown name, 403 for `self` or `outside_root`);
  the `HUB_AGENT_ALLOWED_PROJECTS` allowlist is **not** applied to reads. The service is
  validated and the logs are followed.
- `POST /v1/rescan`: reloads the host registry and recomputes project status from Docker. It is a
  lightweight pass: Docker `stats` and `ddev describe` stay on the background loops, so the call
  answers quickly on a host with many projects. The startup skeleton is already published, and
  newly discovered projects are announced immediately and enriched by the next background tick.
  Returns the number of known projects after refresh.
- Streams (`actions`, `logs`, `events`) respond with
  `Content-Type: application/x-ndjson`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`.

---

## 4. JSON schemas

The schemas below reproduce `agent/hub_agent/models.py` exactly. Default values
are Pydantic's; a field without a default is always present.

### 4.1 `ProjectStatus`

```json
"running" | "stopped" | "degraded" | "starting" | "stopping" | "missing"
```

Computation rules (SPECS §5.4.3): missing approot → `missing`; all containers running and
none unhealthy → `running`; no container → `stopped`; no running container (or at least one
unhealthy) → `degraded`; action in progress → `starting` (start/restart) or `stopping` (stop).

### 4.2 `SystemInfo` — response of `GET /v1/system`

| Field | Type | Default |
|---|---|---|
| `ddev_version` | string | required |
| `docker_version` | string | required |
| `os` | string | required |
| `hostname` | string | required |
| `cpu_count` | integer | required |
| `memory_total_bytes` | integer | required |
| `memory_available_bytes` | integer | required |
| `load_average` | array\<number\> | required |

```json
{
  "ddev_version": "v1.25.5",
  "docker_version": "29.1.2",
  "os": "Docker Desktop",
  "hostname": "ddev-hub-hub-agent",
  "cpu_count": 8,
  "memory_total_bytes": 8217731072,
  "memory_available_bytes": 6527377408,
  "load_average": [0.74, 0.96, 1.0]
}
```

Values of `unknown` are possible if a tool or a host mount is unavailable; the route never
returns 500 for a failed probe.

### 4.3 `ServiceState`

| Field | Type | Default | Note |
|---|---|---|---|
| `name` | string | required | container or described service name |
| `service` | string \| null | `null` | `com.docker.compose.service` |
| `status` | string | `""` | Docker state (`running`, `exited`, …) |
| `health` | string \| null | `null` | `healthy`, `unhealthy`, `starting` |
| `url` | string \| null | `null` | service URL (except `web`) |
| `ports` | array\<string\> | `[]` | `host:container` pairs |

### 4.4 `ProjectState`

| Field | Type | Default | Note |
|---|---|---|---|
| `name` | string | `""` | registry name |
| `approot` | string | `""` | host path of the project |
| `status` | `ProjectStatus` | `"missing"` | see §4.1 |
| `self` | boolean | `false` | the `ddev-hub` project itself (hidden by the web) |
| `outside_root` | boolean | `false` | approot missing, relative or outside `HUB_PROJECTS_ROOT` |
| `cpu_percent` | number | `0.0` | sum of container CPU |
| `memory_mb` | number | `0.0` | sum of container RAM (MB) |
| `disk_bytes` | integer | `0` | project directory size |
| `disk_label` | string | `""` | stable binary label, e.g. `447.3 MB` |
| `type` | string | `""` | DDEV type (`php`, `drupal11`, …) |
| `docroot` | string | `""` | configured docroot |
| `cms` | string | `""` | `Drupal`, `WordPress`, `Laravel`, … |
| `cms_version` | string | `""` | detected CMS version |
| `php_version` | string | `""` | PHP version |
| `webserver` | string | `""` | `nginx-fpm`, `apache-fpm`, … |
| `database` | string | `""` | e.g. `mariadb 11.8` |
| `branch` | string | `""` | git branch read from `.git/HEAD` |
| `last_commit_at` | string \| null | `null` | ISO 8601 UTC timestamp of the last commit read from `.git/logs/HEAD` (reflog tail) |
| `urls` | array\<string\> | `[]` | public URLs (https, http, additions) |
| `mailpit_url` | string \| null | `null` | Mailpit URL if exposed |
| `services` | array\<`ServiceState`\> | `[]` | containers attached to the project |
| `last_seen` | string \| null | `null` | ISO 8601 UTC timestamp of the last pass |

```json
{
  "name": "audit",
  "approot": "/home/dev/projects/audit",
  "status": "running",
  "self": false,
  "outside_root": false,
  "cpu_percent": 36.68,
  "memory_mb": 469.78,
  "disk_bytes": 469050456,
  "disk_label": "447.3 MB",
  "type": "php",
  "docroot": "",
  "cms": "",
  "cms_version": "",
  "php_version": "8.4",
  "webserver": "nginx-fpm",
  "database": "mariadb 11.8",
  "branch": "feat/wom-front",
  "last_commit_at": "2026-11-28T14:32:10+00:00",
  "urls": ["https://audit.ddev.site", "http://audit.ddev.site"],
  "mailpit_url": "https://audit.ddev.site:8026",
  "services": [
    {
      "name": "ddev-audit-web",
      "service": "web",
      "status": "running",
      "health": "healthy",
      "url": null,
      "ports": ["80:28062", "443:21543", "8025:26755"]
    }
  ],
  "last_seen": "2026-12-01T15:06:19.474477+00:00"
}
```

### 4.5 `DiskUsage`

| Field | Type | Default |
|---|---|---|
| `mount` | string | required |
| `total_bytes` | integer | required |
| `used_bytes` | integer | required |
| `free_bytes` | integer | required |
| `percent` | number | required |

### 4.6 `HostMetrics` — payload of `metrics.host`

| Field | Type | Default |
|---|---|---|
| `cpu_percent` | number | required |
| `memory_total_bytes` | integer | required |
| `memory_used_bytes` | integer | required |
| `memory_available_bytes` | integer | required |
| `memory_percent` | number | required |
| `load_average` | array\<number\> | `[]` |
| `disks` | array\<`DiskUsage`\> | `[]` |
| `timestamp` | string | required (ISO 8601 UTC) |

### 4.7 `ProjectMetrics` — payload of `metrics.projects`

| Field | Type | Default |
|---|---|---|
| `cpu_percent` | number | required |
| `memory_mb` | number | required |
| `container_count` | integer | required |

### 4.8 `ContainerMetrics` (internal)

Model used by Docker aggregation; **never returned as-is** by a route. Only its
aggregate `ProjectMetrics` is exposed.

| Field | Type | Default |
|---|---|---|
| `container_id` | string | required |
| `name` | string | required |
| `site_name` | string \| null | `null` |
| `service` | string \| null | `null` |
| `cpu_percent` | number | required |
| `memory_bytes` | integer | required |
| `memory_limit_bytes` | integer | required |
| `memory_percent` | number | required |

---

## 5. NDJSON streams: actions and logs

### 5.1 Format

Each event is **one compact JSON line** terminated by `\n`:
separators `,` and `:` without spaces, `ensure_ascii=False`. Output decoding errors are
replaced (`utf-8`, `replace`).

Output line:

```json
{"type":"line","stream":"stdout","line":"text of the line"}
```

End of command:

```json
{"type":"exit","code":0}
```

`stderr` is merged into `stdout`: there is only one `stream`, always `"stdout"`.

### 5.2 `start` / `stop` / `restart` actions

- Executed command: `ddev <action>` (`start`, `stop` or `restart` only), with
  `cwd = approot` of the project and `DDEV_NONINTERACTIVE=true` in the environment.
- Launched via `asyncio.create_subprocess_exec`, **argument list**, **never a shell**.
- Because it runs with `cwd = approot`, `ddev start`/`restart` executes the project's own
  `.ddev` configuration (hooks, compose overrides, `web-build/Dockerfile`) with the agent's
  privileges. Only trusted projects should be managed; see the managed project trust model in
  `docs/ARCHITECTURE.md` §1.3.
- All output lines are emitted, then **a single** `exit` event with the `ddev` process
  code.
- **Timeout**: 10 minutes (`action_timeout_seconds=600`). On expiry, the process receives
  SIGTERM then SIGKILL after 10 s, and the stream ends with:

```json
{"type":"exit","code":124,"timeout":true}
```

- **Launch failure** (missing binary, `OSError`, internal exception before the stream): the agent emits

```json
{"type":"exit","code":1,"error":"action_failed"}
```

  The project lock is always released (`finally`), and the state is refreshed.
- **Client disconnect** during an action: the process receives SIGTERM, then SIGKILL after
  10 s; no `exit` event is delivered because the connection is closed.
- Only one order at a time per project; the lock is taken **before** the response is created, so
  a busy project returns a real **409** `agent.project_busy` without a partial stream.

### 5.3 Logs `GET /v1/projects/{name}/logs`

- Executed command: `ddev logs -s <service> --tail <tail> -f`, with `cwd = approot`,
  `DDEV_NONINTERACTIVE=true`, `stderr` merged into `stdout`.
- Parameters:
  - `service`: **required**, regex `^[a-z0-9_-]+$`; any violation → **422**.
  - `tail`: integer, **1 ≤ tail ≤ 1000**, default **200**; any violation → **422**.
- The stream **follows** (`-f`): it has **no timeout** and ends only if `ddev logs`
  stops or the client disconnects.
- No action lock is taken: logs can be followed during a `start`/`stop`/`restart`.
- On disconnect, SIGTERM then SIGKILL after 10 s; no `exit` is delivered then.
- An invalid project name or one absent from the registry returns **404**
  `agent.project_not_found`; the `self` project or an `outside_root` entry returns **403**
  `agent.project_forbidden`. These checks run before the stream opens.

---

## 6. `/v1/events` stream

Infinite NDJSON stream, one line per event, with the same streaming headers. The agent
replays **no** history: a reconnecting client must re-read `GET /v1/projects` to
resynchronize its state, then continue the stream.

### 6.1 Exact types

| Type | Payload | Cadence |
|---|---|---|
| `project.added` | `{"type":"project.added","project":ProjectState}` | on each newly detected project |
| `project.updated` | `{"type":"project.updated","project":ProjectState}` | on each change (except `last_seen`), action status change, modified disk size |
| `project.removed` | `{"type":"project.removed","name":"<project>"}` | when a project disappears from the registry |
| `metrics.host` | `{"type":"metrics.host","metrics":HostMetrics}` | every **2 s** |
| `metrics.projects` | `{"type":"metrics.projects","projects":{"<project>":ProjectMetrics}}` | every **5 s** |
| `heartbeat` | `{"type":"heartbeat","timestamp":"<ISO 8601 UTC>"}` | every **15 s** |

Examples:

```json
{"type":"project.added","project":{"name":"hub-e2e","approot":"/home/dev/projects/hub-e2e","status":"stopped","self":false,"outside_root":false,"cpu_percent":0.0,"memory_mb":0.0,"disk_bytes":0,"disk_label":"","type":"php","docroot":"","cms":"","cms_version":"","php_version":"","webserver":"","database":"","branch":"","urls":[],"mailpit_url":null,"services":[],"last_seen":"2026-12-01T15:00:00+00:00"}}
{"type":"project.updated","project":{"…":"full ProjectState"}}
{"type":"project.removed","name":"hub-e2e"}
{"type":"metrics.host","metrics":{"cpu_percent":2.5,"memory_total_bytes":8217731072,"memory_used_bytes":1651023872,"memory_available_bytes":6566707200,"memory_percent":20.1,"load_average":[0.84,0.98,1.0],"disks":[{"mount":"/","total_bytes":821776384,"used_bytes":446464,"free_bytes":821329920,"percent":0.05}],"timestamp":"2026-12-01T15:06:42.649550+00:00"}}
{"type":"metrics.projects","projects":{"audit":{"cpu_percent":36.68,"memory_mb":469.78,"container_count":4}}}
{"type":"heartbeat","timestamp":"2026-12-01T15:06:43.775659+00:00"}
```

### 6.2 Background loops and TTL

- `metrics.host`: loop every 2 s (psutil on `/host/proc`, `statvfs` on `/hostfs` and
  `HUB_DISK_MOUNTS`).
- `metrics.projects`: loop every 5 s (Docker API `stats`, aggregated per project).
  Running-container stats are read with a bounded thread pool (default 6 workers), and
  Docker stats are not collected by the initial discovery pass.
- `heartbeat`: loop every 15 s.
- `ddev describe`: loop every 60 s; the service keeps a **600 s TTL** per project and
  is forced on discovery and on every status change. Descriptions are warmed after the
  skeleton is published, with bounded concurrency (`HUB_ENRICH_CONCURRENCY`, default 6).
- Directory sizes: loop every 60 s; **1800 s TTL** (actual scan about every
  30 min), at most 2 concurrent scans. The first tick is delayed by
  `HUB_STARTUP_SIZES_DELAY` (default 60 s) and each tick measures at most
  `HUB_SIZES_PER_TICK` projects (default 8).
- Docker event bursts are coalesced per site: at most one dispatch per site per
  ~400 ms quiet window (last event wins), so a `ddev start` does not trigger one
  refresh per container event.

### 6.3 Per-subscriber queue

Each subscriber has an `asyncio.Queue` of **256 events**. If it is full, the agent
**drops the oldest** before inserting the new one: publication never blocks the
producer. A client that is too slow therefore loses the oldest events, never the newest.
Disconnection removes the subscriber and its queue.

---

## 7. Security rules

1. **Project name** validated by `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$` **and** present in the current
   registry (`/mnt/ddev-host-config/project_list.yaml`, read-only host copy), otherwise 404.
2. **`self` project** (`DDEV_SITENAME`, default `ddev-hub`): actions and log reads are
   always refused (403). `GET /v1/projects` and `GET /v1/projects/{name}` remain possible.
3. **`outside_root`**: a project whose approot is missing, relative or outside `HUB_PROJECTS_ROOT`
   cannot be started/stopped/restarted or have its logs read (403). It remains visible through
   the list and detail reads.
4. **Allowlist** `HUB_AGENT_ALLOWED_PROJECTS` (comma-separated list):
   - absent or empty → all actions are allowed (subject to rules 1–3);
   - set → only actions on these projects are accepted; the others return 403.
     **Reads, including log reads, remain allowed on all projects** (subject to rules 1–3).
5. **One order at a time per project**: `start`/`stop`/`restart` reserve the project before
   opening the stream; a second concurrent order returns 409. Logs do not use this lock.
6. **Timeout** of 10 minutes on actions; **SIGTERM then SIGKILL after 10 s** on expiry,
   on disconnect or on cancellation.
7. **Execution**: `asyncio.create_subprocess_exec` with an argument list, `cwd=approot`,
   `DDEV_NONINTERACTIVE=true`. **Never** a shell, `shell=True` or `os.system` (verified by the
   architecture tests).
8. **No arbitrary action**: only the strings `start`, `stop`, `restart` are known to the
   runner; any other verb does not exist as a route. The logs service is validated by regex.
9. **No exposed file read**: no route returns file contents; internal reads
   (config, `composer.lock`, `.git/HEAD`, sizes) only feed the `ProjectState` fields.
10. **No port, no network route**: the agent is reachable only through the Unix socket; the
    `web` container sees neither the Docker socket nor the host configuration.
11. **No secret in logs**: the token is never written to stdout/stderr.

---

## 8. Examples

All commands run **inside the container** (web or agent, the `hub-socket` volume is
shared) and read the token on the fly. **Never** copy a real token.

### 8.1 From the `hub-agent` container

```bash
ddev exec -s hub-agent -- bash -lc \
  'curl -fsS --unix-socket /run/hub/agent.sock \
    -H "X-Hub-Agent-Token: $(cat /run/hub/token)" \
    http://localhost/v1/health'
```

```json
{"status":"ok","name":"hub-agent"}
```

### 8.2 From the `web` container

```bash
ddev exec -- bash -lc \
  'curl -fsS --unix-socket /run/hub/agent.sock \
    -H "X-Hub-Agent-Token: $(cat /run/hub/token)" \
    http://localhost/v1/projects'
```

### 8.3 Read routes

```bash
# System (versions, CPU, RAM, load)
ddev exec -s hub-agent -- bash -lc \
  'curl -fsS --unix-socket /run/hub/agent.sock \
    -H "X-Hub-Agent-Token: $(cat /run/hub/token)" \
    http://localhost/v1/system'

# One project
ddev exec -s hub-agent -- bash -lc \
  'curl -fsS --unix-socket /run/hub/agent.sock \
    -H "X-Hub-Agent-Token: $(cat /run/hub/token)" \
    http://localhost/v1/projects/hub-e2e'

# Rescan (registry reload + lightweight status pass)
ddev exec -s hub-agent -- bash -lc \
  'curl -fsS -X POST --unix-socket /run/hub/agent.sock \
    -H "X-Hub-Agent-Token: $(cat /run/hub/token)" \
    http://localhost/v1/rescan'
```

### 8.4 Action (NDJSON stream)

```bash
# -N disables curl buffering
ddev exec -s hub-agent -- bash -lc \
  'curl -sN -X POST --unix-socket /run/hub/agent.sock \
    -H "X-Hub-Agent-Token: $(cat /run/hub/token)" \
    http://localhost/v1/projects/hub-e2e/restart'
```

```json
{"type":"line","stream":"stdout","line":"Starting hub-e2e..."}
{"type":"line","stream":"stdout","line":"Project hub-e2e started"}
{"type":"exit","code":0}
```

### 8.5 Followed logs

```bash
ddev exec -s hub-agent -- bash -lc \
  'curl -sN --unix-socket /run/hub/agent.sock \
    -H "X-Hub-Agent-Token: $(cat /run/hub/token)" \
    "http://localhost/v1/projects/hub-e2e/logs?service=web&tail=200"'
```

### 8.6 Events

```bash
ddev exec -s hub-agent -- bash -lc \
  'timeout 10 curl -sN --unix-socket /run/hub/agent.sock \
    -H "X-Hub-Agent-Token: $(cat /run/hub/token)" \
    http://localhost/v1/events'
```

### 8.7 Error checks

```bash
# Without token → 401
ddev exec -s hub-agent -- bash -lc \
  'curl -s -o /dev/null -w "%{http_code}\n" \
    --unix-socket /run/hub/agent.sock http://localhost/v1/health'

# Unknown route → 404
ddev exec -s hub-agent -- bash -lc \
  'curl -s --unix-socket /run/hub/agent.sock \
    -H "X-Hub-Agent-Token: $(cat /run/hub/token)" \
    http://localhost/v1/nope'
```

```json
{"error":{"code":"agent.not_found","message":"not found"}}
```

---

## 9. Known limitations

- **macOS / WSL2**: the "host" metrics (`/host/proc`, `/hostfs`) describe the **Docker VM**,
  not the macOS host. CPU, RAM, load and disks are those of the VM (SPECS §11). On that machine,
  `HostMetrics` disks reflect the VM.
- **Docker events**: only containers carrying `com.ddev.platform=ddev` are followed
  (`start`, `stop`, `die`, `destroy`, `health_status`). No history is replayed; if the Docker
  daemon is unreachable, the cache is kept and refreshed on return.
- **Followed logs**: `ddev logs -f` only streams the requested `tail` then live output; no
  search, no export, no multiplexing of several services.
- **Process groups**: the agent signals the `ddev` process it started (SIGTERM/SIGKILL),
  not all of its descendants. A Docker operation already sent to the daemon may therefore
  continue daemon-side after a timeout.
- **Disk size**: Python scan without following symbolic links, unreadable entries
  ignored; 1800 s TTL, 2 concurrent scans. The first tick is delayed
  (`HUB_STARTUP_SIZES_DELAY`, default 60 s) and at most `HUB_SIZES_PER_TICK` projects
  (default 8) are measured per tick, so first values arrive progressively on a large
  host. The value may therefore be slightly stale.
- **`ddev describe`**: 600 s TTL and refresh every 60 s; for a stopped project,
  only static information (`.ddev/config.yaml`, CMS, git) is available. Running
  projects are described shortly after the startup skeleton is published, so URLs,
  services and ports may stay empty for a moment.
- **Web-side reconciliation**: the agent replays no history, so the web backend
  periodically re-lists projects (default every 30 s, with a first pass 1 s after an
  empty initial list) to heal events lost between the initial `GET /v1/projects` and
  the SSE subscription. The route list and schemas are unchanged.
- **This machine's allowlist**: `HUB_AGENT_ALLOWED_PROJECTS=hub-e2e` in `.ddev/.env`. Only
  actions on `hub-e2e` are allowed; all others return 403.
- **`self`**: `ddev-hub` appears in `/v1/projects` (`self: true`); it is up to the web to hide it.
- **Pagination**: none. `/v1/projects` returns all projects in the registry.
- **Authentication**: only the shared token. Any process able to read
  `/run/hub/token` and open the socket can call the agent (the socket is not exposed outside the
  volume's containers).
- **422 errors**: standard FastAPI format (`detail`), different from the `error` envelope of the
  other errors.
- **No OpenAPI**: `/docs`, `/redoc` and `/openapi.json` are disabled; this document is the
  reference.

---

## 10. Version

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-01 | Initial documentation: transport, closed list, 10 routes, schemas, NDJSON, events, security, limitations |
