#!/usr/bin/env bash
# Generate the nginx Content-Security-Policy include at container startup.
#
# Writes /etc/nginx/hub-csp.conf containing a single add_header directive.
# The dev websocket origins (wss://<host>:5174, ws://localhost:5174) exist only
# for the Vite HMR dev server and are injected only when HUB_DEV=1. Production
# policies reference no third-party origins: fonts are self-hosted.
#
# Never logs environment values. Set HUB_CSP_CONF to override the output path
# (used by tests).

set -euo pipefail

conf_path="${HUB_CSP_CONF:-/etc/nginx/hub-csp.conf}"
tmp_file="$(mktemp)"

cleanup() {
    rm -f "$tmp_file"
}
trap cleanup EXIT

connect_src="'self'"
if [[ "${HUB_DEV:-0}" == "1" ]]; then
    host="${DDEV_HOSTNAME:-}"
    host="${host%%,*}"
    host="${host//[[:space:]]/}"
    host="${host:-ddev-hub.ddev.site}"
    connect_src="'self' wss://${host}:5174 ws://localhost:5174"
fi

policy="default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; connect-src ${connect_src}; manifest-src 'self'"

printf 'add_header Content-Security-Policy "%s" always;\n' "$policy" > "$tmp_file"

install -m 0644 "$tmp_file" "$conf_path"
