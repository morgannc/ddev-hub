# Contributing to DDEV Hub

DDEV Hub is a DDEV project. Every tool, test, and build runs inside the
containers; nothing is installed on the host.

## Set up the project

```bash
git clone <repository-url> ddev-hub
cd ddev-hub
cp .ddev/.env.example .ddev/.env
# Edit .ddev/.env for your host.
ddev start
ddev hub-adduser you@example.com --admin
ddev hub-build
```

The root `Makefile` provides the same steps as `make install` (create
`.ddev/.env` if missing, start, build, status) and `make rebuild` (rebuild
dependencies and frontend, then restart the whole instance for a deployment).
`make help` lists every target; they only wrap the `ddev` commands below and
never install anything on the host.

Use `ddev hub-status` to check the web API, the agent, the hub version, and IP
filtering. Open <https://ddev-hub.ddev.site>.

`.ddev/.env` is local and secret. It is gitignored and must never be committed.
Only `.ddev/.env.example` is tracked.

In development `HUB_AGENT_ALLOWED_PROJECTS=hub-e2e` is mandatory. The E2E
runner refuses to start if this exact line is missing or different. Never
change it for debugging; use manual tests on a separate installation.

## Infrastructure hygiene

The `forbidden-patterns` CI job scans tracked files for infrastructure
identifiers that must not be public. It reads newline-separated fixed strings
from the `FORBIDDEN_PATTERNS` repository variable, set under Settings → Secrets
and variables → Actions → Variables. Blank lines and lines starting with `#`
are ignored, and the job is skipped when the variable is empty or unset.

Real patterns stay in that variable only: never write them in a tracked file, a
commit message, or a pull request. For local-only files such as an audit note,
add the filename to `.git/info/exclude` (not `.gitignore`) so it stays
untracked.

## Allowed and forbidden commands

Allowed:

- `ddev start`, `ddev stop`, `ddev restart`, `ddev status`, `ddev describe`.
- `ddev hub-status`, `ddev hub-adduser`, `ddev hub-passwd`, `ddev hub-users`.
- `ddev hub-build`, `ddev hub-test`.
- `ddev hub-e2e-setup`, `ddev hub-e2e`, `ddev hub-e2e-teardown`.
- `ddev hub-domain`.
- `ddev exec ...` for a read-only check inside the project containers.

Forbidden:

- Installing Python, Node.js, Playwright, ruff, mypy, or test dependencies on
  the host.
- Running `ddev` commands in another project than `ddev-hub`.
- Starting, stopping, or modifying any project other than `hub-e2e` while
  testing the hub.
- Removing or widening `HUB_AGENT_ALLOWED_PROJECTS` during development.
- Giving the web container a Docker socket, a ddev CLI, `~/.ddev`, project
  directories, or host `/proc` and `/`.

## Code style and quality

- Python: ruff for lint and format, mypy in strict mode, pytest for tests.
  Keep coverage at or above 70% for `agent/` and `backend/`.
- Frontend: ESLint, TypeScript typecheck, and vitest. Run the same checks as
  `ddev hub-test`.
- CI pins GitHub Actions by commit SHA and audits dependencies (`pip-audit`,
  `npm audit`) plus the agent image (Trivy); Dependabot proposes weekly updates.
- Add or change keys in both `web/src/locales/en.json` and
  `web/src/locales/fr.json` in the same change. A test fails when a key is
  missing in either file.
- All documentation is in English. `README.md`, `CONTRIBUTING.md`, `LICENSE`,
  `docs/`, code, identifiers, comments, and commit messages are in English.
  Only user-facing UI text may be in French or English.
- Never leave visible hard-coded UI text outside the i18n files, except proper
  nouns and technical values.

## Scope and architecture

- Read `SPECS.md` first. Section 1.1 is out of scope: do not add server
  identity blocks, Database or Access tabs, scheduled tasks, autostop,
  inactive-project alerts, extra roles, notifications, security settings,
  SSO/OIDC, 2FA, API tokens, a first-run wizard, global power off, fake data,
  `temp-sandbox`, or email delivery.
- `AGENTS.md` is the entry point for AI coding agents and for anyone resuming
  work on the project; read it before large changes.
- The separation between web and agent is absolute. The web container never
  receives Docker or ddev access; every project read and action goes through
  the closed agent API.
- Do not add a dependency without a documented rationale; prefer the libraries
  already pinned in the project (see `docs/ARCHITECTURE.md` §6).
- No third-party runtime requests: fonts are self-hosted from
  `web/public/fonts/` (SIL OFL, license file alongside) and the nginx CSP has no
  external origins. Dev websocket origins are generated only when `HUB_DEV=1`;
  do not add third-party CDNs.
- Use test doubles only inside test directories. The application has no fake
  mode and must never ship simulated data.
- The agent command list is closed. Any new route or action requires a SPECS
  change and a security review.

## Commits

Use Conventional Commits, for example:

```
feat(agent): add project restart stream
fix(web): reject stale session cookies
docs(testing): document manual Linux checks
```

Create one commit per validated subtask. Do not commit generated state or
local configuration. The following paths must never be committed:

- `.ddev/.env` and `.ddev/config.local.yaml`,
- `data/`,
- build output (`web/dist/`, `web/node_modules/`),
- secrets, tokens, credentials, and local logs.

## Pull request checklist

- [ ] The change is within the v1 scope and adds nothing from SPECS §1.1.
- [ ] `ddev hub-test` passes without warnings and coverage stays at or above
      the threshold.
- [ ] `ddev hub-build` succeeds when the frontend changed.
- [ ] `en.json` and `fr.json` have the same keys.
- [ ] The web/agent trust boundary is unchanged, or the change is documented
      and reviewed.
- [ ] New dependencies have a documented rationale (`docs/ARCHITECTURE.md` §6).
- [ ] Documentation in `docs/`, README and CONTRIBUTING is updated in English.
- [ ] No secret, token, credential, `.ddev/.env`, or `data/` content is
      included.
- [ ] Tests were run inside the containers, not on the host.
- [ ] E2E was run when a flow or an agent action changed, and `hub-e2e` was
      torn down afterwards.
