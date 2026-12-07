#!/usr/bin/env bash
## DDEV Hub API daemon (SPECS §6.1).
##
## Started by DDEV as the `api` web_extra_daemon. It applies Alembic
## migrations before starting uvicorn, so the schema is ready when the API
## serves its first request. The SQLite files must be writable by the host
## UID/GID that runs the `hub-*` commands, hence the permissive modes.

set -euo pipefail

DATA_DIR="/var/www/html/data"
mkdir -p "${DATA_DIR}"
# Job logs live in their own directory: the web container must be able to
# read and append `data/jobs/<id>.log` files created by the API daemon.
mkdir -p "${DATA_DIR}/jobs"

# Files created from here on (the SQLite database and its WAL/SHM
# companions) are world-writable: commands run with the host UID.
umask 000

cd /var/www/html/backend
/opt/hub-venv/bin/alembic upgrade head

chmod 0777 "${DATA_DIR}" "${DATA_DIR}/jobs"
chmod 0666 "${DATA_DIR}"/hub.db* 2>/dev/null || true

exec /opt/hub-venv/bin/uvicorn hub_web.main:app --host 127.0.0.1 --port 8088
