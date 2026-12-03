#!/usr/bin/env bash
## Vite development daemon (SPECS §6.1).
##
## Started by DDEV as the `vite` web_extra_daemon. When HUB_DEV is not 1 the
## process stays alive without doing anything so the daemon is always present;
## with HUB_DEV=1 it runs the Vite dev server on 0.0.0.0:5173, exposed by DDEV
## at https://ddev-hub.ddev.site:5174.

set -euo pipefail

export PATH="/usr/local/n/bin:${PATH}"

if [ "${HUB_DEV:-0}" != "1" ]; then
    exec sleep infinity
fi

cd /var/www/html/web
exec npm run dev -- --host 0.0.0.0 --port 5173
