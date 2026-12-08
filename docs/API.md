# DDEV Hub API

Documentation of the web container's HTTP API. Routes are served under the
`/api` prefix, as UTF-8 JSON, by FastAPI/uvicorn on `127.0.0.1:8088`
(nginx proxies `/api`). The API is consumed by the frontend and by operations
commands; it never talks directly to Docker or ddev.

References: [`docs/AGENT_API.md`](AGENT_API.md) for the agent's closed protocol,
[`docs/ARCHITECTURE.md`](ARCHITECTURE.md) for the invariants and the security
model.

## 1. Overview

- Prefix: `/api`.
- Format: JSON (`application/json`), except SSE streams (`text/event-stream`)
  and the CSV export.
- All dates are ISO 8601 UTC; sizes are expressed in bytes (host, disk) or in
  MB (project memory).
- Project, metric and dashboard reads are served from the in-memory state,
  without calling the agent: they remain available if the agent goes down.
- The `self` project (`ddev-hub`) and the projects excluded in settings are
  filtered before any read or SSE broadcast. They behave like unknown names
  (`404`).

## 2. Authentication, sessions and CSRF

- `POST /api/auth/login` checks the email and password (argon2id), then
  installs two cookies:
  - `hub_session`: 32-byte opaque token, `HttpOnly`, `SameSite=Strict`,
    `Secure` over HTTPS, sliding duration `HUB_SESSION_TTL` (12 h by default);
  - `hub_csrf`: CSRF token readable by JavaScript, `SameSite=Strict`.
- Any request other than `GET`, `HEAD` or `OPTIONS` must send the `hub_csrf`
  cookie in the `X-CSRF-Token` header. A missing or different pair produces
  `403 web.csrf_invalid`.
- `GET /api/events` requires a valid session (Viewer included) but no CSRF:
  the browser `EventSource` sends the `hub_session` cookie alone.
- Authenticated responses carry `Cache-Control: no-store`.
- Only the SHA-256 hash of the session token is stored in the database; no
  password, hash or token is ever returned by the API.
- After a password change, all **other** sessions of the user are revoked; the
  current session remains valid.
- While `must_change_password` is true, the frontend redirects to the
  `/change-password` screen and calls `POST /api/profile/password`.
- Login rate limiting: 5 failures per 15 minutes per IP + email pair. The
  response is `429 web.rate_limited` with `Retry-After: 900`.

## 3. Roles and permissions

Roles are fixed and global (SPECS §7.4). No per-project scope.

| Permission | Admin | Viewer | Main routes |
|---|---:|---:|---|
| `projects.view` | yes | yes | projects, metrics, activity, dashboard |
| `projects.logs` | yes | yes | project logs |
| `projects.control` | yes | yes | single and bulk actions |
| `projects.meta` | yes | no | tags / owner |
| `jobs.view` | yes | yes | job list, detail and logs |
| `jobs.cancel` | yes | no | job cancellation |
| `users.manage` | yes | no | users and roles |
| `settings.manage` | yes | no | settings and rescan |
| `audit.view` | yes | no | audit and CSV export |

A Viewer is allowed to start, stop and restart a project, but receives
`403 web.forbidden` on settings, users, roles, audit, OpenAPI, project metadata
and job cancellation.

## 4. Error envelope

Every application error uses the same envelope:

```json
{
  "error": {
    "code": "web.validation_error",
    "message": "validation error",
    "params": { "field": "language" }
  }
}
```

`code` is a stable key translated by the frontend; `message` is an English
fallback; `params` contains interpolation values. No internal detail (SQL,
trace, secret) is returned.

| Status | Common codes | Meaning |
|---|---|---|
| 400 | `web.http_error` | invalid HTTP request |
| 401 | `web.unauthorized`, `web.invalid_credentials` | missing/expired session or invalid credentials |
| 403 | `web.forbidden`, `web.csrf_invalid` | missing permission or invalid CSRF |
| 404 | `web.not_found` | unknown resource, hidden or excluded project |
| 409 | `web.conflict` | project already busy, finished job, anti-lockout guard |
| 422 | `web.validation_error` | invalid body, filter or name |
| 429 | `web.rate_limited` | too many login attempts |
| 500 | `web.internal_error` | internal error, never silently swallowed |
| 502 | `web.agent_unavailable` | agent unreachable (retryable) |
| 503 | `web.not_ready` | state service, jobs or agent client not ready |

FastAPI validation errors also use `422 web.validation_error` with
`params.errors` (without echoing the submitted value). Unsupported methods
return `405 web.method_not_allowed`.

## Route index

```text
GET /api/health
POST /api/auth/login
POST /api/auth/logout
GET /api/auth/me
GET /api/events
GET /api/dashboard
GET /api/metrics/host
GET /api/projects
GET /api/projects/{name}
GET /api/projects/{name}/metrics
POST /api/projects/{name}/actions
POST /api/projects/bulk
GET /api/projects/{name}/logs
PUT /api/projects/{name}/meta
GET /api/projects/{name}/activity
POST /api/discovery/rescan
GET /api/jobs
GET /api/jobs/{id}
GET /api/jobs/{id}/logs
POST /api/jobs/{id}/cancel
GET /api/users
POST /api/users
PUT /api/users/{id}
DELETE /api/users/{id}
POST /api/users/{id}/reset-password
POST /api/users/{id}/revoke-sessions
GET /api/roles
GET /api/audit
GET /api/audit/export.csv
GET /api/settings
PUT /api/settings
GET /api/profile
PUT /api/profile
POST /api/profile/password
GET /api/system/info
GET /api/openapi.json
```

## 5. Real-time events (SSE)

### GET /api/events

Server-Sent Events stream of state updates. An authenticated session is
required, Viewer included: the browser automatically sends the `hub_session`
cookie to the `EventSource`. Without a valid session, the response is
`401 web.unauthorized` (`GET` does not require a CSRF token). The stream
contains only visible projects: `self` and excluded projects are never
broadcast. nginx IP filtering applies upstream.

- Heartbeat: every 15 s.
- Resume: optional `Last-Event-ID` header; the value is the `id` of the last
  received event. A non-integer identifier is ignored.
- Types: `project.added`, `project.updated`, `project.removed`,
  `metrics.host`, `metrics.projects`, `job.updated`, `notification`,
  `heartbeat`.
- No translated text is sent: notifications carry a key and parameters.
- Errors before the stream: `401 web.unauthorized` (missing, expired or invalid
  session), `503 web.not_ready` (in-memory state unavailable).

```text
id: 42
event: project.updated
data: {"type":"project.updated","project":{"name":"audit","status":"running"}}

: ping
```

### Project logs and job logs

`GET /api/projects/{name}/logs` and `GET /api/jobs/{id}/logs` are also SSE
streams. `log` frames carry one line of text; the terminal `end` frame carries
the status and/or exit code. For project logs, an agent outage during the stream
becomes an `error` frame with `{"code":"web.agent_unavailable"}`.

## 6. Authentication and identity

### POST /api/auth/login

Body:

```json
{ "email": "admin@example.com", "password": "..." }
```

`200` response:

```json
{
  "user": {
    "id": 1,
    "email": "admin@example.com",
    "name": "Admin",
    "role": "admin",
    "language": "fr",
    "active": true,
    "must_change_password": false
  },
  "role": "admin",
  "permissions": [
    "projects.view",
    "projects.logs",
    "projects.control",
    "projects.meta",
    "jobs.view",
    "jobs.cancel",
    "users.manage",
    "settings.manage",
    "audit.view"
  ],
  "must_change_password": false,
  "has_admin": true,
  "default_language": "en"
}
```

Errors: `401 web.invalid_credentials` (unknown, inactive email or wrong
password, without distinction), `429 web.rate_limited`, `422
web.validation_error`.

### POST /api/auth/logout

Auth + CSRF. Revokes the current session and expires both cookies.
`204` response. Errors: `401 web.unauthorized`, `403 web.csrf_invalid`.

### GET /api/auth/me

Optional auth. Returns the same envelope as login; without a session, `user`
and `role` are `null`, `permissions` is empty and `has_admin` indicates whether
an administrator exists. Always responds `200`. `default_language` (`en` or
`fr`) reflects `HUB_DEFAULT_LANGUAGE` and is always present, including with
`user: null`: the frontend uses it as the last resort in the language resolution
order (profile, localStorage, browser, default).

## 7. System and health

### GET /api/health

Public probe. `200` response:

```json
{ "web": "ok", "agent": "ok" }
```

`agent` is `down` if the socket, the token or the agent request fails; the route
always responds `200`.

### GET /api/system/info

Auth (any role). Read-only information for the Settings / System screen. `200`
response even if the agent is unreachable:

```json
{
  "hub_version": "0.1.0",
  "agent": "ok",
  "ip_filter_enabled": true,
  "public_url": "https://ddev-hub.ddev.site",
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

If the agent is down: `agent: "down"` and all agent/host fields are `null`.
`ip_filter_enabled` reflects a non-empty `HUB_ALLOWED_IPS`; `public_url` reflects
`HUB_PUBLIC_URL`. Error: `401 web.unauthorized`.

### GET /api/openapi.json

**Admin only.** Returns the OpenAPI schema generated by FastAPI
(`application/json`). The public `/docs`, `/redoc` and `/openapi.json` routes are
disabled and return `404`. Errors: `401 web.unauthorized` for an anonymous
request, `403 web.forbidden` for a Viewer.

```json
{
  "openapi": "3.1.0",
  "info": { "title": "DDEV Hub API", "version": "0.1.0" },
  "paths": {
    "/api/settings": { "get": {}, "put": {} },
    "/api/profile": { "get": {}, "put": {} }
  }
}
```

## 8. Dashboard and metrics

### GET /api/dashboard

Permission `projects.view` (Viewer included). `200` response:

```json
{
  "kpis": {
    "total": 6,
    "running": 3,
    "stopped": 2,
    "degraded": 1,
    "missing": 0,
    "jobs_running": 1,
    "jobs_queued": 0
  },
  "alerts": [
    { "code": "agent.down", "severity": "error", "params": {} },
    { "code": "project.degraded", "severity": "warning", "params": { "project": "gamma" } },
    { "code": "project.missing", "severity": "warning", "params": { "project": "delta" } },
    { "code": "security.ip_filter_disabled", "severity": "warning", "params": {} },
    { "code": "host.disk_high", "severity": "warning", "params": { "mount": "/", "percent": 91.2 } }
  ],
  "recent_activity": [],
  "running_jobs": [],
  "host": null,
  "agent_connected": false
}
```

Possible alerts: `agent.down`, `project.degraded`, `project.missing`,
`security.ip_filter_disabled` (admin only, when `HUB_ALLOWED_IPS` is empty) and
`host.disk_high` (disk > 85 %). No "inactive project" alert.
Errors: `401`, `403`, `503 web.not_ready` if the in-memory state is not ready.

### GET /api/metrics/host?range=15m

Permission `projects.view`. Accepted windows: `1m`, `5m`, `15m`, `1h`, `6h`,
`24h` (long windows are capped at the 15 min retention). `200` response:

```json
{
  "range": "15m",
  "seconds": 900,
  "points": [
    {
      "cpu_percent": 12.5,
      "memory_total_bytes": 8217731072,
      "memory_used_bytes": 3000000000,
      "memory_percent": 36.5,
      "load_average": [0.7, 0.8, 0.9],
      "disks": [
        { "mount": "/", "total_bytes": 100000000000, "used_bytes": 50000000000, "free_bytes": 50000000000, "percent": 50.0 }
      ],
      "timestamp": "2026-12-02T08:00:00+00:00"
    }
  ]
}
```

Errors: `401`, `403`, `422 web.validation_error` (unknown `range`).

## 9. Projects

### GET /api/projects?status=&type=&php=&tag=&owner=&q=&sort=

Permission `projects.view`. Optional, combinable filters:

- `status`: `running`, `stopped`, `degraded`, `starting`, `stopping`,
  `missing`;
- `type`: DDEV type (`php`, `drupal11`, …);
- `php`: exact PHP version;
- `tag`: metadata tag;
- `owner`: exact owner (empty string accepted);
- `q`: case-insensitive search on name, approot, CMS and branch;
- `sort`: `name` (default), `status`, `cpu`, `memory`, `disk`; prefix `-` for
  descending order.

`200` response: `{"projects": [ ... ]}`. Each project uses the agent's
`ProjectState` schema (`name`, `approot`, `status`, `outside_root`,
`cpu_percent`, `memory_mb`, `disk_bytes`, `type`, `php_version`, `urls`,
`services`, etc.) enriched with `tags` (list) and `owner` (string). `self` and
excluded projects are absent. An `outside_root` project is displayed without
action buttons in the UI. Errors: `401`, `403`, `422` (unknown `sort`),
`503`.

`last_activity` (ISO 8601 UTC or `null`) is the most recent activity date of the
project: the maximum between `last_commit_at` (last commit read by the agent in
`.git/logs/HEAD`) and the last action known to the hub for this project (audit
entry or job). Two aggregate SQL queries are enough, regardless of the number of
projects. `GET /api/projects/{name}` exposes the same field.

### GET /api/projects/{name}

Permission `projects.view`. Returns a visible project with `tags` and `owner`.
Errors: `401`, `403`, `404 web.not_found` (unknown name, `self` or excluded),
`503`.

### GET /api/projects/{name}/metrics?range=15m

Permission `projects.view`. Same `range` validation as host metrics. `200`
response:

```json
{
  "range": "15m",
  "seconds": 900,
  "points": [
    { "cpu_percent": 12.0, "memory_mb": 256.0, "container_count": 3 }
  ]
}
```

Errors: `401`, `403`, `404`, `422`, `503`.

### POST /api/projects/{name}/actions

Permission `projects.control` (Viewer included) + CSRF. Body:

```json
{ "action": "start" }
```

`action` is `start`, `stop` or `restart`. `201` response: the job object
(`id`, `type`, `project`, `status: "queued"`, `user_id`, ISO dates,
`exit_code`, `log_path`, `error`). A job is created then executed by the pool;
one queued/running job per project. Errors: `401`, `403` (permission or CSRF),
`404` (unknown/hidden project), `409 web.conflict` (project already busy),
`422`, `503 web.not_ready`.

### POST /api/projects/bulk

Permission `projects.control` (Viewer included) + CSRF. Body:

```json
{ "action": "restart", "projects": ["alpha", "beta"] }
```

Between 1 and 50 projects. `202` response:

```json
{
  "jobs": [ { "id": "…", "project": "alpha", "type": "restart", "status": "queued" } ],
  "errors": [ { "project": "beta", "code": "web.conflict" } ]
}
```

An unknown, hidden or already busy project does not interrupt the batch: it is
added to `errors` and the others are processed. Errors: `401`, `403`, `422`
(empty or too long list), `503`.

### GET /api/projects/{name}/logs?service=web&tail=200

Permission `projects.logs` (Viewer included). Read-only SSE stream proxied from
the agent. `service` must match `^[a-z0-9_-]+$`; `tail` ranges from 1 to 1000
(200 by default). Frames: `log` (one line), `end` (`{"code":0}`) or `error`
(`{"code":"web.agent_unavailable"}`). Errors before the stream: `401`, `403`,
`404`, `422`, `502 web.agent_unavailable` if the agent is down, `503`.

### PUT /api/projects/{name}/meta

Permission `projects.meta` (**Admin**) + CSRF. Body:

```json
{ "tags": ["client", "prod"], "owner": "Morgan" }
```

At most 20 tags, 32 characters per tag, 120 characters for `owner`; unique
tags, without `<`/`>`. `200` response: `{"tags": [...], "owner": "..."}`.
Errors: `401`, `403` (Viewer forbidden), `404`, `422`, `503`.

### GET /api/projects/{name}/activity

Permission `projects.view`. Returns the last 50 audit entries targeting the
project and the last 20 jobs, from newest to oldest:

```json
{
  "audit": [
    { "id": 12, "at": "2026-12-02T08:00:00+00:00", "user_id": 1, "user_email": "admin@example.com", "ip": "203.0.113.10", "action": "project.meta", "target": "alpha", "result": "success", "details": {} }
  ],
  "jobs": []
}
```

Errors: `401`, `403`, `404`, `503`.

### POST /api/discovery/rescan

Permission `settings.manage` (**Admin**) + CSRF. Asks the agent to reload its
registry and rerun a `ddev describe` pass. No start/stop/restart action is
performed. `200` response: `{"status":"ok"}`. Audit `discovery.rescan` success
or failure. Errors: `401`, `403`, `502 web.agent_unavailable` if the agent is
down, `503`.

## 10. Jobs

Jobs are created by the action routes; they never run inside the web container.
The worker calls the agent, writes `data/jobs/<id>.log` and broadcasts progress.

### GET /api/jobs?status=&project=

Permission `jobs.view` (Viewer included). Optional filters `status` (`queued`,
`running`, `success`, `failed`, `cancelled`) and `project` (valid name). Sorted
from newest to oldest, without pagination. `200` response:
`{"jobs": [ ... ]}`. Errors: `401`, `403`, `422` (invalid status or name),
`503`.

### GET /api/jobs/{id}

Permission `jobs.view`. Returns a job or `404 web.not_found`. Errors: `401`,
`403`, `404`, `503`.

### GET /api/jobs/{id}/logs

Permission `jobs.view`. SSE stream: replays the persisted file then follows the
broker until the job ends. `log` frames with an incremental `id`, then `end`
with `{"status":"success","exit_code":0}`. Errors before the stream: `401`,
`403`, `404`, `503`.

### GET /api/jobs/{id}/logs.txt

Permission `jobs.view`. Text download of the persisted log file (`read_log`),
without following the live broker. `200` response with
`Content-Type: text/plain; charset=utf-8` and
`Content-Disposition: attachment; filename="{id}.log"`. A job without a file
returns an empty body. Errors: `401`, `403`, `404` (unknown job), `503`.

### POST /api/jobs/{id}/cancel
Permission `jobs.cancel` (**Admin**) + CSRF. Cancels a `queued` or `running`
job; the worker closes the agent stream, which kills the process. `200`
response: the job with `status: "cancelled"`. Errors: `401`, `403` (Viewer
forbidden), `404`, `409 web.conflict` (job already finished), `503`.

## 11. Users and roles

All these routes require `users.manage` (**Admin**); mutations additionally
require CSRF.

### GET /api/users

List sorted by email, without `password_hash`. `200` response:

```json
[
  {
    "id": 1,
    "email": "admin@example.com",
    "name": "Admin",
    "role": "admin",
    "language": "fr",
    "active": true,
    "must_change_password": false,
    "created_at": "2026-12-01T12:00:00+00:00",
    "last_login_at": "2026-12-02T08:00:00+00:00"
  }
]
```

### POST /api/users

Body: `{"email","name","role":"admin|viewer","language":"en|fr"}`.
`201` response: the public user plus `temporary_password`, displayed **only
once**, with `must_change_password: true`. No email is sent.
Errors: `401`, `403`, `409 web.conflict` (existing email), `422`.

### PUT /api/users/{id}

Partial body: `name`, `role`, `language`, `active`. The email is immutable.
`200` response: public user. Anti-lockout guard: it is impossible to demote or
disable oneself, or to remove the last active administrator.
Errors: `401`, `403`, `404`, `409 web.conflict`, `422`.

### DELETE /api/users/{id}

`204` response. Revokes sessions then deletes the account; refuses self-deletion
and removal of the last administrator. Errors: `401`, `403`, `404`, `409`.

### POST /api/users/{id}/reset-password

`200` response: public user + new `temporary_password` displayed once,
`must_change_password: true`, all sessions revoked. Errors: `401`, `403`, `404`.

### POST /api/users/{id}/revoke-sessions

`204` response, all sessions of the user are revoked. Errors: `401`, `403`,
`404`.

### GET /api/roles

Read-only permission matrix, in the stable SPECS §7.4 order:

```json
{
  "permissions": [
    { "key": "projects.view", "admin": true, "viewer": true },
    { "key": "projects.meta", "admin": true, "viewer": false },
    { "key": "settings.manage", "admin": true, "viewer": false }
  ]
}
```

Errors: `401`, `403`.

## 12. Audit

### GET /api/audit?from=&to=&user=&action=&limit=&offset=

Permission `audit.view` (**Admin**). Inclusive filters `from`/`to` (ISO 8601),
`user` (numeric id or email, case-insensitive) and `action`. Sorted `at DESC`,
`id DESC`. Pagination: `limit` 1–1000 (200 by default), `offset` ≥ 0. `200`
response:

```json
{
  "entries": [
    {
      "id": 42,
      "at": "2026-12-02T08:00:00+00:00",
      "user_id": 1,
      "user_email": "admin@example.com",
      "ip": "203.0.113.10",
      "action": "settings.update",
      "target": "excluded_projects",
      "result": "success",
      "details": { "count": 1 }
    }
  ],
  "total": 1
}
```

`total` counts all rows matching the filters, not only the page. Errors: `401`,
`403`, `422` (`from` > `to`, invalid date, limit), `503`.

### GET /api/audit/export.csv?from=&to=&user=&action=

Permission `audit.view` (**Admin**). Same filters, all rows, sorted `at ASC`.
`200` response `text/csv; charset=utf-8` with
`Content-Disposition: attachment; filename="ddev-hub-audit.csv"`. Columns:
`at, user_id, user_email, ip, action, target, result, details`. Exported text
cells starting with `=`, `+`, `-`, `@`, a tab or a carriage return are prefixed
with an apostrophe to prevent spreadsheet formula injection; the JSON API
response is unchanged. Errors: `401`, `403`, `422`.

## 13. Settings

### GET /api/settings

Permission `settings.manage` (**Admin**). Sorted list of excluded projects, read
from the database:

```json
{ "excluded_projects": ["legacy", "sandbox"] }
```

Errors: `401`, `403`.

### PUT /api/settings

Permission `settings.manage` (**Admin**) + CSRF. Body:

```json
{ "excluded_projects": ["legacy", "sandbox"] }
```

At most 100 names, unique, matching `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$`. The list
is saved as sorted JSON, applied immediately to the in-memory state (subsequent
reads and SSE), then audited as `settings.update`. `200` response: the sorted
list. A write error returns `500 web.internal_error` and is never silent.
Errors: `401`, `403`, `422`, `500`, `503`.

## 14. Profile

### GET /api/profile

Auth (Viewer included). Returns the public user (never the hash) and their
permissions:

```json
{
  "user": {
    "id": 2,
    "email": "viewer@example.com",
    "name": "Viewer",
    "role": "viewer",
    "language": "fr",
    "active": true,
    "must_change_password": false
  },
  "permissions": ["projects.view", "projects.logs", "projects.control", "jobs.view"]
}
```

Error: `401 web.unauthorized`.

### PUT /api/profile

Auth + CSRF. Body:

```json
{ "name": "Morgan", "language": "fr" }
```

`name` is 1 to 120 characters (leading/trailing spaces removed), `language` is
`en` or `fr`. Audit `profile.update`. `200` response: same envelope as
`GET /api/profile`. Errors: `401`, `403` (CSRF), `422`.

### POST /api/profile/password

Auth + CSRF. Body:

```json
{ "current_password": "...", "new_password": "..." }
```

Checks the old password, enforces the 12–1024 length, refuses a new password
identical to the old one, hashes with argon2id, sets `must_change_password` to
`false`, revokes all other sessions and keeps the current session. Audit
`profile.password`. `200` response: `{"status":"ok"}`.

A wrong old password returns `422 web.validation_error` with
`params.field = "current_password"` (not `401`), to avoid confusion with an
invalid session. Errors: `401`, `403` (CSRF), `422`, `500`.

## 15. Limitations and integration notes

- **Excluded / self projects**: never listed, never broadcast over SSE, and not
  found by name (`404`).
- **Agent down**: `/api/health` returns `agent: "down"`, the dashboard emits the
  `agent.down` alert, `/api/system/info` stays `200` with `null` versions, and
  in-memory reads continue. Actions, project logs and rescan return
  `502 web.agent_unavailable`; routes that require the state service return
  `503 web.not_ready`.
- **409 job busy**: only one `queued`/`running` job per project; other actions
  return `409 web.conflict` (single) or an `errors` entry (bulk).
- **429 login**: 5 failures / 15 min / IP + email, with `Retry-After: 900`.
- **202 bulk**: bulk actions are accepted then executed asynchronously; only
  per-project errors are reported.
- **201 job**: a single action creates a job and responds `201` before it runs.
- **OpenAPI**: the schema is available only through `GET /api/openapi.json` for
  an Admin; `/docs`, `/redoc` and `/openapi.json` are disabled.
- **System down**: ddev/Docker/OS/CPU/RAM fields are `null` if the agent is
  unreachable.
- **Password change**: the current session remains valid, the others are
  revoked; new access uses the new password.
- Real actions (start/stop/restart) are executed by the agent, never by the web
  API. See [`docs/AGENT_API.md`](AGENT_API.md) and
  [`docs/ARCHITECTURE.md`](ARCHITECTURE.md).
