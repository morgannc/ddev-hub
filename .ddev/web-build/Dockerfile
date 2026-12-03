# DDEV Hub web image customization.
#
# DDEV appends this file to its generated Dockerfile, so there is no FROM
# line here. It installs a reproducible CPython 3.12 interpreter and the
# minimal web API dependencies into /opt/hub-venv. Docker CLI and the ddev
# CLI are deliberately NOT installed: the web container must stay isolated
# from Docker and from the host DDEV configuration.
#
# The dependency versions below must match backend/requirements.txt, which
# is the single reference for the project.
#
# Build arguments (pinned).
ARG UV_VERSION=0.13.10
ARG PYTHON_VERSION=3.12.16
ARG FASTAPI_VERSION=0.165.0
ARG UVICORN_VERSION=0.55.0
ARG HTTPX_VERSION=0.29.0
ARG PYDANTIC_SETTINGS_VERSION=2.16.3
ARG SQLALCHEMY_VERSION=2.0.44
ARG ALEMBIC_VERSION=1.16.5
ARG ARGON2_CFFI_VERSION=25.1.0
ARG SSE_STARLETTE_VERSION=3.0.2

# Playwright browser runtime (E2E). The version must match the pinned
# @playwright/test devDependency in web/package.json; browsers are installed
# into the image at build time, never on the host and never by the app.
ARG PLAYWRIGHT_VERSION=1.55.0

# Agent runtime dependencies installed only so `ddev hub-test` can import the
# agent package inside the web container. These versions must match
# agent/requirements.txt. No Docker CLI, no ddev CLI and no socket are added.
ARG DOCKER_VERSION=7.2.0
ARG PSUTIL_VERSION=7.2.2
ARG PYYAML_VERSION=6.0.4
ARG WATCHFILES_VERSION=1.3.0

# Test and quality tools. These versions must match the *-dev requirements
# files; they are installed into the same venv but are never runtime
# dependencies of the web container.
ARG PYTEST_VERSION=8.4.2
ARG PYTEST_ASYNCIO_VERSION=1.2.0
ARG PYTEST_COV_VERSION=7.0.0
ARG RUFF_VERSION=0.14.5
ARG MYPY_VERSION=1.18.2
ARG TYPES_PYYAML_VERSION=6.0.12.20261122

SHELL ["/bin/bash", "-c"]

# uv is used only to install a standalone CPython build. Nothing is
# installed on the host; everything happens at image build time.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

RUN curl -LsSf "https://astral.sh/uv/${UV_VERSION}/install.sh" \
    | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh

# Managed, self-contained CPython under /opt so it is readable by the web
# user and independent from the distribution Python.
ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python
ENV UV_PYTHON_PREFERENCE=only-managed
ENV UV_LINK_MODE=copy

RUN uv python install "${PYTHON_VERSION}" \
    && uv venv --python "${PYTHON_VERSION}" --seed /opt/hub-venv

RUN uv pip install --python /opt/hub-venv/bin/python --no-cache \
        "fastapi==${FASTAPI_VERSION}" \
        "uvicorn[standard]==${UVICORN_VERSION}" \
        "httpx==${HTTPX_VERSION}" \
        "pydantic-settings==${PYDANTIC_SETTINGS_VERSION}" \
        "sqlalchemy==${SQLALCHEMY_VERSION}" \
        "alembic==${ALEMBIC_VERSION}" \
        "argon2-cffi==${ARGON2_CFFI_VERSION}" \
        "sse-starlette==${SSE_STARLETTE_VERSION}"

# Agent dependencies required by the agent unit tests in `hub-test`
# (registry parser/watcher). They stay test-time only for this container.
RUN uv pip install --python /opt/hub-venv/bin/python --no-cache \
        "docker==${DOCKER_VERSION}" \
        "psutil==${PSUTIL_VERSION}" \
        "PyYAML==${PYYAML_VERSION}" \
        "watchfiles==${WATCHFILES_VERSION}"

# Test tooling for `ddev hub-test`. No Docker CLI and no ddev CLI here: the
# web container stays isolated from Docker and the host DDEV configuration.
RUN uv pip install --python /opt/hub-venv/bin/python --no-cache \
        "pytest==${PYTEST_VERSION}" \
        "pytest-asyncio==${PYTEST_ASYNCIO_VERSION}" \
        "pytest-cov==${PYTEST_COV_VERSION}" \
        "ruff==${RUFF_VERSION}" \
        "mypy==${MYPY_VERSION}" \
        "types-PyYAML==${TYPES_PYYAML_VERSION}"

# Record the exact interpreter version in the build log.
RUN /opt/hub-venv/bin/python --version

# Install Chromium and its system dependencies at image build time, using the
# Node runtime already present in the base image. The web container needs no
# Docker or ddev CLI for this. Browsers live outside the project tree so they
# are shared by every mounted copy of the app.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN export PATH="/usr/local/n/bin:${PATH}" \
    && npx --yes "playwright@${PLAYWRIGHT_VERSION}" install --with-deps chromium \
    && chmod -R a+rX /ms-playwright \
    && test -n "$(find /ms-playwright -maxdepth 3 -type f -name chrome -print -quit)"

# Neutral fallback so nginx can always parse its configuration, even if the
# startup allowlist script has not run yet. The entrypoint replaces it.
RUN mkdir -p /etc/nginx \
    && printf '# neutral fallback: HUB_ALLOWED_IPS not processed yet\n' \
        > /etc/nginx/hub-allowlist.conf

# The stock ddev-webserver image ships a non-functional `ddev` shim for
# interactive users. Remove it: the web container must have no ddev CLI.
RUN rm -f /usr/local/bin/ddev
