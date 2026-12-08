#!/usr/bin/env bash
## DDEV Hub API daemon (SPECS §6.1).
##
## Started by DDEV as the `api` web_extra_daemon. It applies Alembic
## migrations before starting uvicorn, so the schema is ready when the API
## serves its first request.
##
## `data/` is a bind mount of the host project directory, so the SQLite
## database (which stores password hashes, sessions and the audit trail) and
## the job logs must never be readable or writable by other local users.
## Everything here runs under the same host UID that serves the API and runs
## `ddev hub-adduser`, so restrictive modes work without changing ownership.
## Directories are 0700; the database, its WAL/SHM companions and job logs
## are 0600.

set -euo pipefail

DATA_DIR="/var/www/html/data"
install -d -m 0700 "${DATA_DIR}"
# Job logs live in their own directory: the web container must be able to
# read and append `data/jobs/<id>.log` files created by the API daemon.
install -d -m 0700 "${DATA_DIR}/jobs"

# Files created from here on (the SQLite database and its WAL/SHM
# companions) stay private to the host UID that runs the `hub-*` commands.
umask 077

cd /var/www/html/backend
/opt/hub-venv/bin/alembic upgrade head

chmod 0700 "${DATA_DIR}" "${DATA_DIR}/jobs"
chmod 0600 "${DATA_DIR}"/hub.db* 2>/dev/null || true
chmod 0600 "${DATA_DIR}"/jobs/*.log 2>/dev/null || true

exec /opt/hub-venv/bin/uvicorn hub_web.main:app --host 127.0.0.1 --port 8088
