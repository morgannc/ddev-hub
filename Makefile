# DDEV Hub - host-side shortcuts for the DDEV commands.
#
# Every target stays on the host and delegates to `ddev` or to the tracked
# `.ddev/` commands. Nothing is installed for real: Python, Node.js and the
# test dependencies live inside the containers (see CONTRIBUTING.md).
#
# Usage: make help

SHELL := /bin/bash
.DEFAULT_GOAL := help

PROJECT := ddev-hub
ENV_FILE := .ddev/.env
ENV_EXAMPLE := .ddev/.env.example
DEV_URL := https://ddev-hub.ddev.site
DDEV ?= ddev
NONINTERACTIVE ?= DDEV_NONINTERACTIVE=true

.PHONY: help install rebuild up down restart status logs ps \
        build test test-unit test-agent test-backend test-e2e \
        e2e-setup e2e e2e-teardown \
        adduser passwd users domain \
        dev dev-off env check-deps clean

help: ## Show this help.
	@printf 'DDEV Hub - make targets\n\n'
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z0-9_-]+:.*?## / {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@printf '\nEnvironment overrides: DDEV=<bin> NONINTERACTIVE=<cmd>\n'

check-deps: ## Fail early when ddev is not installed.
	@command -v $(DDEV) >/dev/null 2>&1 || { \
		printf 'make: %s not found; install DDEV 1.24+ first\n' "$(DDEV)" >&2; exit 1; }

# --- Lifecycle -------------------------------------------------------------

install: check-deps env ## First install: create .ddev/.env, start, build.
	$(DDEV) start
	$(DDEV) hub-build
	$(MAKE) --no-print-directory status
	@printf '\nNext: make adduser EMAIL="you@example.com" [ADMIN=1]\n'
	@printf 'Open: %s\n' "$(DEV_URL)"

env: ## Create .ddev/.env from the example when missing (never overwrites).
	@if [ -f $(ENV_FILE) ]; then \
		printf 'env: %s already exists, left untouched\n' "$(ENV_FILE)"; \
	elif [ -f $(ENV_EXAMPLE) ]; then \
		cp $(ENV_EXAMPLE) $(ENV_FILE); \
		printf 'env: created %s from %s - edit it, then make restart\n' "$(ENV_FILE)" "$(ENV_EXAMPLE)"; \
	else \
		printf 'env: %s missing\n' "$(ENV_EXAMPLE)" >&2; exit 1; \
	fi

rebuild: check-deps ## Rebuild images, deps and frontend, then restart everything.
	$(DDEV) stop || true
	$(DDEV) restart
	$(DDEV) hub-build
	$(MAKE) --no-print-directory status

up: check-deps ## Start the project.
	$(DDEV) start

down: check-deps ## Stop the project.
	$(DDEV) stop

restart: check-deps ## Restart the project (applies .ddev/.env changes).
	$(DDEV) restart

status: check-deps ## Show web, agent, hub version and IP filtering.
	$(DDEV) hub-status

logs: check-deps ## Tail the web container logs.
	$(DDEV) logs -f

ps: check-deps ## Describe the project containers.
	$(DDEV) describe

# --- Build & tests ---------------------------------------------------------

build: check-deps ## Build the frontend into web/dist.
	$(DDEV) hub-build

test: check-deps ## Run every check: ruff, mypy, pytest, lint, typecheck, vitest.
	$(DDEV) hub-test

test-unit: test ## Alias for `test` (unit + static checks).

test-agent: check-deps ## Agent ruff, mypy and pytest with coverage.
	$(DDEV) exec bash -lc 'cd /var/www/html/agent && /opt/hub-venv/bin/ruff check . && /opt/hub-venv/bin/ruff format --check . && /opt/hub-venv/bin/mypy && /opt/hub-venv/bin/pytest --cov=hub_agent --cov-fail-under=70'

test-backend: check-deps ## Backend ruff, mypy and pytest with coverage.
	$(DDEV) exec bash -lc 'cd /var/www/html/backend && /opt/hub-venv/bin/ruff check . && /opt/hub-venv/bin/ruff format --check . && /opt/hub-venv/bin/mypy && /opt/hub-venv/bin/pytest --cov=hub_web --cov-fail-under=70'

test-e2e: e2e-setup e2e e2e-teardown ## Full E2E sequence: setup, run, teardown.

e2e-setup: check-deps ## Create and start the hub-e2e project.
	$(DDEV) hub-e2e-setup

e2e: check-deps ## Run the Playwright suite against hub-e2e.
	$(DDEV) hub-e2e $(E2E_ARGS)

e2e-teardown: check-deps ## Delete the hub-e2e project.
	$(DDEV) hub-e2e-teardown

# --- Administration --------------------------------------------------------

adduser: check-deps ## Create a user: make adduser EMAIL=... [ADMIN=1].
	@test -n "$(EMAIL)" || { printf 'make: EMAIL is required (make adduser EMAIL=you@example.com)\n' >&2; exit 2; }
	$(DDEV) hub-adduser $(EMAIL) $(if $(filter 1 yes true,$(ADMIN)),--admin)

passwd: check-deps ## Change a password: make passwd EMAIL=...
	@test -n "$(EMAIL)" || { printf 'make: EMAIL is required\n' >&2; exit 2; }
	$(DDEV) hub-passwd $(EMAIL)

users: check-deps ## List users or enable/disable one (EMAIL=... ENABLE=0|1).
	$(DDEV) hub-users $(if $(EMAIL),$(if $(filter 0 no false,$(ENABLE)),--disable,$(if $(ENABLE),--enable)) $(EMAIL))

domain: check-deps ## Add or remove a public domain: make domain FQDN=... [REMOVE=1].
	@test -n "$(FQDN)" || { printf 'make: FQDN is required (make domain FQDN=hub.example.com)\n' >&2; exit 2; }
	$(DDEV) hub-domain $(if $(filter 1 yes true,$(REMOVE)),--remove) $(FQDN)

dev: check-deps ## Enable the Vite dev daemon (sets HUB_DEV=1) and restart.
	$(MAKE) --no-print-directory env
	@grep -q '^HUB_DEV=' $(ENV_FILE) \
		&& sed -i.bak 's/^HUB_DEV=.*/HUB_DEV=1/' $(ENV_FILE) && rm -f $(ENV_FILE).bak \
		|| printf 'HUB_DEV=1\n' >> $(ENV_FILE)
	$(DDEV) restart
	@printf 'Vite dev: https://ddev-hub.ddev.site:5174\n'

dev-off: check-deps ## Disable the Vite dev daemon (sets HUB_DEV=0) and restart.
	@if grep -q '^HUB_DEV=' $(ENV_FILE) 2>/dev/null; then \
		sed -i.bak 's/^HUB_DEV=.*/HUB_DEV=0/' $(ENV_FILE) && rm -f $(ENV_FILE).bak; \
	fi
	$(DDEV) restart

clean: check-deps ## Remove local build artifacts (never .ddev/.env or data/).
	rm -rf web/dist web/test-results web/playwright-report
	@printf 'clean: removed web/dist and Playwright reports\n'
