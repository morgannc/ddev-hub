#!/usr/bin/env bash
# Generate the nginx IP allowlist from HUB_ALLOWED_IPS at container startup.
#
# Writes /etc/nginx/hub-allowlist.conf:
#   - one "allow <ip|cidr>;" line per valid entry, then "deny all;"
#   - or a comment-only, neutral file when HUB_ALLOWED_IPS is empty
#
# Invalid entries are ignored. If the variable is non-empty but nothing valid
# remains, the result is "deny all;". Never logs the variable or any secret.

set -euo pipefail

conf_path="/etc/nginx/hub-allowlist.conf"
tmp_file="$(mktemp)"

cleanup() {
    rm -f "$tmp_file"
}
trap cleanup EXIT

raw="${HUB_ALLOWED_IPS:-}"

if [[ -z "${raw//[[:space:],]/}" ]]; then
    printf '# HUB_ALLOWED_IPS is empty: IP filtering disabled\n' > "$tmp_file"
else
    if ! /opt/hub-venv/bin/python - "$raw" > "$tmp_file" <<'PY'
import ipaddress
import sys

for item in sys.argv[1].split(","):
    item = item.strip()
    if not item:
        continue
    try:
        network = ipaddress.ip_network(item, strict=False)
    except ValueError:
        continue
    print(f"allow {network.with_prefixlen};")
print("deny all;")
PY
    then
        # Fail closed: an allowlist was requested but could not be built.
        printf 'deny all;\n' > "$tmp_file"
    fi
fi

install -m 0644 "$tmp_file" "$conf_path"
