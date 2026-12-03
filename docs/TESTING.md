# DDEV Hub tests

This document describes the unit tests, the Playwright E2E tests, the manual
tests to run on a real server, and the associated operations commands. Tests and
builds go through DDEV; no dependency is installed on the host. Only ad-hoc host
checks (`grep`, `git`, `htop`, `df`) run outside the containers.

## 1. Unit tests and static checks

```bash
ddev hub-test
```

The command runs in the web container and chains, stopping at the first failure:

1. `ruff check agent backend`;
2. `ruff format --check agent backend`;
3. `mypy` in strict mode on `agent/` then `backend/`;
4. `pytest` for the agent then for the backend;
5. `npm run lint`, `npm run typecheck` and `npm run test -- --run` (vitest)
   in `web/`.

Minimum coverage is 70 % for `agent/` and `backend/`. To measure it separately:

```bash
ddev exec bash -lc 'cd /var/www/html/agent && /opt/hub-venv/bin/pytest --cov=hub_agent --cov-fail-under=70'
ddev exec bash -lc 'cd /var/www/html/backend && /opt/hub-venv/bin/pytest --cov=hub_web --cov-fail-under=70'
```

The architecture security tests are part of the suite and verify that the web
container has neither a Docker socket nor `~/.ddev`, that the agent exposes no
port and no routing label, and that a request without a token returns 401. They
can also be checked by hand:

```bash
ddev exec bash -lc 'test ! -e /var/run/docker.sock && echo web-no-docker'
ddev exec bash -lc 'test ! -e /mnt/ddev-host-config && echo web-no-ddev-config'
ddev exec -s hub-agent -- sh -lc 'test -z "$VIRTUAL_HOST$HTTP_EXPOSE$HTTPS_EXPOSE" && echo agent-no-route'
ddev exec -s hub-agent -- sh -lc 'curl -s -o /dev/null -w "%{http_code}\n" --unix-socket /run/hub/agent.sock http://localhost/v1/health'
```

The last check must print `401`.

The startup-performance behaviour is covered by focused regression tests: the
skeleton is published before enrichment and the loops wait for it
(`test_startup_uses_a_skeleton_pass_without_metrics`,
`test_loops_wait_for_the_skeleton_before_running`,
`test_skeleton_publishes_added_before_enrichment_without_metrics`), enrichment
concurrency is bounded (`test_enrichment_is_bounded_by_concurrency`), the
filesystem cache invalidates on signature change and TTL
(`test_mtime_change_invalidates_cache`,
`test_ttl_expiry_rereads_identical_signature`,
`test_refresh_files_bypasses_valid_cache`), Docker stats are collected in
parallel (`test_docker_collector_parallelizes_stats_and_isolates_failures`),
event bursts coalesce (`test_rapid_events_for_one_site_coalesce_to_last`,
`test_rapid_events_for_two_sites_dispatch_once_each`), sizes respect the
per-tick limit (`test_refresh_limit_bounds_computation_and_later_ticks`,
`test_sizes_loop_passes_the_configured_limit`), and the backend heals startup
races (`test_reconcile_discovers_project_created_before_subscription`,
`test_event_during_reconcile_is_not_lost`).

## 2. Playwright E2E tests

Prerequisites:

- the stack is running (`ddev start`) and `ddev hub-status` shows
  `web: ok` and `agent: ok`;
- `.ddev/.env` contains exactly `HUB_AGENT_ALLOWED_PROJECTS=hub-e2e`;
- an admin account exists. The runner loads the admin credentials from an
  unversioned local file without displaying them; they must never be put in the
  repository or in this document.

Full sequence:

```bash
ddev hub-e2e-setup
ddev hub-e2e
ddev hub-e2e-teardown
```

`hub-e2e-setup` creates `${HUB_PROJECTS_ROOT}/hub-e2e`, starts that project and
requests a rescan from the agent until it appears. `hub-e2e` runs Playwright
**in the web container** against the real stack (nginx, API, agent, real
Docker). `hub-e2e-teardown` removes the project and its directory.

### Precondition and refusal proof

`hub-e2e` first checks the exact line
`HUB_AGENT_ALLOWED_PROJECTS=hub-e2e`. If it is missing or different, the runner
refuses to start. It then selects another project from the registry and calls
`POST /v1/projects/<other>/start`: the agent must respond `403` before any
process launch. The test fails if the code is not `403`, which proves that the
allowlist is effective.

Consequences:

- never widen or remove `HUB_AGENT_ALLOWED_PROJECTS` for debugging;
- never run the scenarios on a project other than `hub-e2e`;
- always run `hub-e2e-teardown`, even after a failure, to remove the container,
  the directory and the registry entry.

The scenarios cover login, the mandatory password change, the live dashboard,
`hub-e2e` discovery, start/stop/restart with job logs, web service logs, creating
a Viewer and their rights, the 403 pages, excluding/re-including a project,
audit, refusal outside the allowlist, and the FR/EN switch.

## 3. Public domain (`ddev hub-domain`)

The command runs on the host, in `ddev-hub` only. It validates the FQDN then
writes `additional_fqdns` into `.ddev/config.local.yaml` (gitignored) via a
Python helper in the web container. It neither reads nor modifies `.ddev/.env`.
A DDEV restart is triggered only if the file changed.

```bash
ddev hub-domain hub.example.com
ddev hub-domain --remove hub.example.com
```

The certificate is the one the DDEV router already serves for the machine's
other projects (wildcard, DDEV Let's Encrypt or custom certificate). DNS must
resolve the domain. Without an interactive terminal, the command restarts DDEV
with `DDEV_NONINTERACTIVE=true` to avoid blocking on a `sudo` prompt for
`/etc/hosts`: the domain must therefore already be resolved by DNS, which is the
case on a server configured with a wildcard.

Checks:

```bash
grep -n 'hub.example.com' .ddev/config.local.yaml
ddev hub-status
git status --short
```

Expected: the entry is added then removed, `hub-status` shows `web: ok` and
`agent: ok`, and `.ddev/config.local.yaml` does not appear in `git status`.

## 4. Manual tests on a Linux server (SPECS §9)

These tests validate what automation cannot prove. They are done on a Linux
server preferably, with a real domain name.

- [ ] **Installation with wildcard.** The DDEV router serves a wildcard and
      public DNS points to the server. `ddev start` succeeds, the UI is served
      over HTTPS and the certificate is valid.
- [ ] **Public domain.** `ddev hub-domain hub.example.com` adds the domain,
      restarts DDEV, and the UI responds on `https://hub.example.com`.
- [ ] **IP filtering and banner.** With `HUB_ALLOWED_IPS` set, a request from a
      non-allowed IP receives `403`; an allowed IP passes. Without filtering,
      the admin sees the warning banner (`ip_filter_enabled=false`).
- [ ] **Dashboard alerts.** Check the five possible codes:
      `agent.down`, `project.degraded`, `project.missing`,
      `security.ip_filter_disabled` (admin only) and `host.disk_high`
      (disk > 85 %). No "inactive project" banner must appear.
- [ ] **Real projects.** The listed projects match `ddev list`; states, URLs,
      PHP versions and services are consistent with `ddev describe`.
- [ ] **Real start/stop.** Start then stop a real project from the UI.
      Containers change state, job logs scroll and the dashboard updates without
      a reload.
- [ ] **Host stats.** Compare CPU, RAM, disks and load with `htop` and `df` on
      the server. Values must stay in the same order of magnitude and move
      together.
- [ ] **macOS.** Verify the local installation on the same machine (not a remote
      server), keeping in mind the limitations: "host" stats are those of the
      Docker VM and a project started from the hub runs without Mutagen
      (`performance_mode: none`). Check the `HUB_HOST_PROC` and `HUB_HOST_ROOT`
      mounts defined in `.ddev/.env` (Compose defaults `/proc` and `/`): disk
      and process metrics must stay consistent with `df` and `htop` in the VM.
- [ ] **Languages.** Switch FR/EN on every screen; no raw text must appear and
      keys must stay in sync.

Reminder: only projects under `HUB_PROJECTS_ROOT` can be started. The others are
shown with the `outside_root` warning and without action buttons.

## 5. Troubleshooting

- **Slow Playwright build on first startup.** The web image installs Chromium
  and its system dependencies. The first `ddev start` or `ddev debug rebuild`
  may take several minutes; subsequent ones reuse the image.
- **Frontend build skipped.** The `post-start` hook only builds the frontend if
  `web/dist/index.html` is missing. If the build was skipped or failed, run it
  explicitly again: `DDEV_OFFLINE=false ddev restart`, then `ddev hub-build`.
- **Slow agent rescan.** `hub-e2e-setup` waits for `hub-e2e` to appear in the
  registry. If the delay expires, check `ddev hub-status`, inspect the agent
  logs, then rerun `ddev hub-e2e-setup`. Do not bypass the wait by changing the
  allowlist.
- **Slow first details.** The project list is published before descriptions and
  sizes, so empty URLs or disk values right after startup are expected. Check
  `HUB_ENRICH_CONCURRENCY`, `HUB_STARTUP_SIZES_DELAY` and `HUB_SIZES_PER_TICK`
  in `.ddev/.env` and the agent logs; lower values reduce host load but spread
  the details over more ticks. Sizes fill in progressively over several minutes
  on a large registry.
- **E2E refuses to start.** Check the exact line
  `HUB_AGENT_ALLOWED_PROJECTS=hub-e2e` in `.ddev/.env`, the presence of the admin
  account and the `agent: ok` state. The runner never displays the token or the
  credentials.
- **UI unavailable after an environment change.** Variables are injected at
  startup: run `ddev restart`.

No secret, token, password or `.ddev/.env` content must be published in test
reports, tickets or commits.
