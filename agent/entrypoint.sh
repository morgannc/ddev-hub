#!/bin/bash
# DDEV Hub agent entrypoint.
#
# Starts as root to:
#   - join the GID that owns the host Docker socket,
#   - create the `hub` user with the host UID/GID (DDEV_UID/DDEV_GID),
#   - seed a writable $HOME/.ddev from the read-only host mount and force
#     `performance_mode: none`,
#   - prepare the shared /run/hub directory and the agent token,
# then drops privileges with setpriv and runs uvicorn on the Unix socket.
#
# The token is never echoed to stdout/stderr.

set -euo pipefail

HOME_DIR="/home/hub"
export HOME="$HOME_DIR"

DDEV_UID="${DDEV_UID:?DDEV_UID is required}"
DDEV_GID="${DDEV_GID:?DDEV_GID is required}"
TOKEN_FILE="${HUB_AGENT_TOKEN_FILE:-/run/hub/token}"
SOCKET_PATH="/run/hub/agent.sock"
HOST_CONFIG="/mnt/ddev-host-config"

# --- Docker socket group -----------------------------------------------------
# The container user must be able to open the mounted Docker socket. The GID
# depends on the host (Docker Desktop, Colima, Linux daemon).
if [ -S /var/run/docker.sock ]; then
    socket_gid="$(stat -c '%g' /var/run/docker.sock)"
    if ! getent group "$socket_gid" >/dev/null 2>&1; then
        groupadd -g "$socket_gid" hubdocker
    fi
    socket_group="$(getent group "$socket_gid" | cut -d: -f1)"
fi

# --- Host UID/GID group and user --------------------------------------------
# DDEV_GID may already exist in the image (e.g. gid 20 is dialout on Debian);
# reuse it rather than failing, and use the same numeric GID.
if ! getent group "$DDEV_GID" >/dev/null 2>&1; then
    groupadd -g "$DDEV_GID" hub
fi
if ! getent passwd "$DDEV_UID" >/dev/null 2>&1; then
    # Host UIDs are often below Debian's UID_MIN; relax the accounting bounds
    # so useradd does not emit a misleading warning in the container logs.
    useradd -u "$DDEV_UID" -g "$DDEV_GID" -d "$HOME_DIR" -m -s /bin/sh \
        -K UID_MIN=100 -K UID_MAX=60000 hub
else
    existing_user="$(getent passwd "$DDEV_UID" | cut -d: -f1)"
    usermod -d "$HOME_DIR" -g "$DDEV_GID" "$existing_user"
fi
agent_user="$(getent passwd "$DDEV_UID" | cut -d: -f1)"

if [ -n "${socket_group:-}" ]; then
    usermod -aG "$socket_group" "$agent_user"
fi

mkdir -p "$HOME_DIR"
chown "$DDEV_UID:$DDEV_GID" "$HOME_DIR"

# --- Seed the working DDEV home ---------------------------------------------
# The registry copy on the read-only mount is the source of truth for
# projects; this writable copy is only what the embedded ddev CLI needs.
seed_dir="$HOME_DIR/.ddev"
mkdir -p "$seed_dir"
for item in global_config.yaml project_list.yaml bin; do
    if [ -e "$HOST_CONFIG/$item" ] && [ ! -e "$seed_dir/$item" ]; then
        cp -r "$HOST_CONFIG/$item" "$seed_dir/$item" 2>/dev/null || true
    fi
done

if [ ! -f "$seed_dir/global_config.yaml" ]; then
    printf 'performance_mode: none\n' > "$seed_dir/global_config.yaml"
fi
# Mutagen cannot be driven from inside the container; force plain bind mounts.
if grep -q '^performance_mode:' "$seed_dir/global_config.yaml"; then
    sed -i -E 's/^(performance_mode:).*/\1 none/' "$seed_dir/global_config.yaml"
else
    printf 'performance_mode: none\n' >> "$seed_dir/global_config.yaml"
fi

chown -R "$DDEV_UID:$DDEV_GID" "$seed_dir"

# --- Shared socket directory and token --------------------------------------
mkdir -p /run/hub
# Remove a socket left over from a previous container generation.
rm -f "$SOCKET_PATH"

if [ ! -s "$TOKEN_FILE" ]; then
    # 32 random bytes as lowercase hex, written 0600. No output on success.
    umask 077
    head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$TOKEN_FILE"
fi
chown "$DDEV_UID:$DDEV_GID" "$TOKEN_FILE"
chmod 0600 "$TOKEN_FILE"

chown "$DDEV_UID:$DDEV_GID" /run/hub
chmod 0775 /run/hub

# --- Drop privileges and run ------------------------------------------------
exec setpriv \
    --reuid "$DDEV_UID" \
    --regid "$DDEV_GID" \
    --init-groups \
    env HOME="$HOME_DIR" \
    /opt/hub-agent-venv/bin/uvicorn hub_agent.main:app \
        --uds "$SOCKET_PATH" \
        --workers 1
