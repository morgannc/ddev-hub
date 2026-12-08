# DDEV Hub agent image.
#
# Python 3.12 slim base with the Docker CLI, the ddev CLI and the agent
# virtualenv. The entrypoint starts as root only to prepare the working HOME,
# the shared socket directory and the token, then drops to the host UID/GID
# before running uvicorn. No port is exposed: the agent is reachable only
# through the Unix socket in the hub-socket volume.

FROM python:3.15-slim-bookworm

# ddev CLI version installed in the image (must match the host).
ARG DDEV_VERSION=v1.25.6

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/home/hub

SHELL ["/bin/bash", "-c"]

# Base tools plus the Docker CLI (client only, no daemon). `util-linux`
# provides setpriv for the root-to-user switch; `procps` provides ps for
# diagnostics. The DDEV CLI needs the Docker CLI and its compose/buildx
# plugins to drive projects.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        gnupg \
        util-linux \
        procps \
        tar \
    && install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/debian/gpg \
        | gpg --dearmor -o /etc/apt/keyrings/docker.gpg \
    && chmod a+r /etc/apt/keyrings/docker.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
        > /etc/apt/sources.list.d/docker.list \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        docker-ce-cli \
        docker-buildx-plugin \
        docker-compose-plugin \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# DDEV CLI linux binary for the image architecture.
#
# The tarball checksum is verified against the release `checksums.txt` before
# installation: a tampered or truncated download aborts the build, which
# protects this privileged image (the only one with the Docker socket).
RUN ARCH="$(dpkg --print-architecture)" \
    && ASSET="ddev_linux-${ARCH}.${DDEV_VERSION}.tar.gz" \
    && curl -fsSL "https://github.com/ddev/ddev/releases/download/${DDEV_VERSION}/checksums.txt" \
        -o /tmp/checksums.txt \
    && curl -fsSL "https://github.com/ddev/ddev/releases/download/${DDEV_VERSION}/${ASSET}" \
        -o "/tmp/${ASSET}" \
    && grep " ${ASSET}\$" /tmp/checksums.txt > /tmp/ddev-checksum.txt \
    && cd /tmp \
    && sha256sum -c /tmp/ddev-checksum.txt \
    && tar -xzf "/tmp/${ASSET}" -C /tmp \
    && install -m 0755 /tmp/ddev /usr/local/bin/ddev \
    && rm -rf "/tmp/${ASSET}" /tmp/checksums.txt /tmp/ddev-checksum.txt /tmp/ddev \
        /tmp/mkcert /tmp/ddev-hostname /tmp/ddev_bash_completion.sh \
        /tmp/ddev_fish_completion.sh /tmp/ddev_zsh_completion.sh

# Agent virtualenv, installed from the pinned requirements file that is kept
# in the image at /app/requirements.txt for traceability.
COPY requirements.txt /app/requirements.txt
RUN python3 -m venv /opt/hub-agent-venv \
    && /opt/hub-agent-venv/bin/pip install --no-cache-dir -r /app/requirements.txt

WORKDIR /app

COPY hub_agent /app/hub_agent
COPY entrypoint.sh /usr/local/bin/hub-agent-entrypoint.sh
RUN chmod 0755 /usr/local/bin/hub-agent-entrypoint.sh

# No EXPOSE and no final USER: the entrypoint starts as root, prepares the
# runtime directories, then drops to the host UID/GID with setpriv.
ENTRYPOINT ["/usr/local/bin/hub-agent-entrypoint.sh"]
