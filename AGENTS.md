# AGENTS.md

Guidance for AI coding agents (and anyone resuming work on DDEV Hub). Read this
file before making changes, then follow the linked documents for depth. This
file summarizes the non-negotiable rules; `SPECS.md` and
`docs/ARCHITECTURE.md` remain the source of truth.

## What this project is

DDEV Hub (`ddev-hub`) is an open-source web application that runs **as a DDEV
project**. It discovers the DDEV projects on a machine and lets authenticated
users start, stop, restart, and read the logs of those projects from one place.

Two containers, strictly separated:

- `web` — nginx + React frontend + FastAPI API + SQLite. **No** Docker socket,
  **no** `ddev` CLI, **no** `~/.ddev`, **no** project directories, **no** host
  `/proc` or `/`.
- `hub-agent` — the only privileged component. Listens on the Unix socket
  `/run/hub/agent.sock`, exposes a closed list of commands, and is never
  reachable from the network.

The separation is absolute. Every read of project state and every action goes
through the closed agent API. See `docs/ARCHITECTURE.md` and
`docs/AGENT_API.md`.

## Golden rules

1. Everything runs **inside DDEV**. Do not install Python, Node.js, Playwright,
   ruff, mypy, or test dependencies on the host. Use `ddev hub-*` or
   `ddev exec` only.
2. Never widen the trust boundary: the web container must never receive Docker
   or ddev access. The agent command list is closed; new routes require a
   `SPECS.md` change and a security review.
3. `HUB_AGENT_ALLOWED_PROJECTS=hub-e2e` is mandatory in development. Never
   remove or change that line; the E2E runner refuses to start otherwise.
4. No fake mode and no simulated data in the application. Test doubles live
   only under test directories.
5. `ddev hub-test` must pass (ruff, ruff format check, mypy strict, pytest for
   `agent/` and `backend/`, frontend lint, typecheck, vitest) with coverage at
   or above 70% for `agent/` and `backend/`.
6. Do not add a dependency without a documented rationale; prefer libraries
   already pinned in the project (`docs/ARCHITECTURE.md` §6).

## Scope (do not add)

`web/` must not contain, and new work must not add, anything from `SPECS.md`
§1.1: server identity block, Database/Access tabs, scheduled tasks, autostop,
inactive-project alerts, roles other than Admin/Viewer, notifications, security
settings, SSO/OIDC, 2FA, API tokens, first-run wizard, global power off, fake
data, `temp-sandbox`, or email delivery.

## Repository map

| Path | Role |
|---|---|
| `agent/` | Python package `hub_agent` + `Dockerfile`. Registry, Docker state, metrics, enrichment, sizes, DDEV runner, security, events. |
| `backend/` | Python package `hub_web`. FastAPI routes, auth/sessions/CSRF, jobs, audit, settings, SSE, SQLAlchemy + Alembic. |
| `web/` | React + Vite + TanStack Router + Tailwind + shadcn. Typed API client, React Query, i18n (`locales/en.json`, `locales/fr.json`). |
| `web/e2e/` | Playwright scenarios (admin, smoke, viewer), `hub-e2e` only. |
| `.ddev/` | DDEV config, `hub-*` commands, nginx, compose, entrypoints, scripts. |
| `data/` | Runtime state, gitignored: `hub.db`, `jobs/*.log`. |
| `docs/` | ARCHITECTURE, API, AGENT_API, TESTING. |

## Languages and conventions

- All documentation (`README.md`, `CONTRIBUTING.md`, `AGENTS.md`, `SPECS.md`,
  `docs/`), code, identifiers, comments, and commit messages are in **English**.
- Only user-facing UI text may be in **French or English**.
- UI text goes through i18n. Add keys in both `en.json` and `fr.json` in the
  same change; a test fails when keys are out of sync.
- Python: ruff (lint + format), mypy strict, pytest. Frontend: ESLint,
  TypeScript typecheck, vitest.
- Commits use Conventional Commits, one commit per validated change.

## Everyday commands

```bash
ddev start                 # start the stack
ddev hub-build             # install frontend deps and build web/dist
ddev hub-test              # full test suite and static checks
ddev hub-adduser you@example.com --admin
ddev hub-status            # web, agent, version, IP filtering
ddev hub-e2e-setup && ddev hub-e2e && ddev hub-e2e-teardown   # E2E on hub-e2e
```

`make help` lists host wrappers for the same commands. `make install` is the
first-install shortcut.

## Where to go next

- Behaviour and scope: `SPECS.md`.
- Components, trust boundaries, module map: `docs/ARCHITECTURE.md`.
- Web HTTP API: `docs/API.md`. Agent protocol: `docs/AGENT_API.md`.
- Tests (unit, E2E, manual Linux): `docs/TESTING.md`.
- Architectural decisions and rejected alternatives: `docs/ARCHITECTURE.md` §6.

## What is intentionally absent

Earlier versions of this repository kept a UI prototype and a previous manager
as read-only references during the rewrite. They are no longer needed and were
removed from the working tree; the delivered `web/`, `agent/`, and `backend/`
contain the complete implementation.
