SHELL := /bin/bash
UV ?= uv
STATE_DIR ?= .openfactory
COMPOSE ?= docker compose -f $(if $(wildcard $(STATE_DIR)/compose.yaml),$(STATE_DIR)/compose.yaml,compose.yaml) --project-directory .
CLI ?= ./bin/openfactory

.PHONY: help install cli dev-backend dev-cockpit sandbox-image up down logs test test-cli lint demo smoke sandbox-check reset status doctor

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

install: ## Install backend (uv workspace) and cockpit (pnpm) dependencies
	$(UV) sync --all-packages --all-extras
	cd cockpit && pnpm install

cli: ## Build the openfactory CLI into ./bin
	cd cli && go build -o ../bin/openfactory ./cmd/openfactory

dev-backend: ## Run the backend on :8000 (the test factory is opt-in: OPENFACTORY_TESTING=1)
	OPENFACTORY_TESTING=$${OPENFACTORY_TESTING:-0} $(UV) run uvicorn openfactory.api.app:app --reload --port 8000

dev-cockpit: ## Run the cockpit dev server on :5173
	cd cockpit && pnpm dev

sandbox-image: ## Build the sandbox image used for real OpenCode runs
	docker build -t $${OPENFACTORY_SANDBOX_IMAGE:-openfactory-sandbox:dev} -f docker/sandbox/Dockerfile docker/sandbox

up: cli ## Start the full stack (dev: builds from the checkout via the CLI)
	$(CLI) up

down: ## Stop the stack
	$(CLI) down

logs: ## Tail stack logs
	$(COMPOSE) logs -f

test: ## Run backend and CLI tests
	$(UV) run pytest backend/tests
	$(MAKE) test-cli

test-cli: ## Run the Go CLI tests (skipped when Go is not installed)
	@if command -v go >/dev/null 2>&1; then cd cli && go test ./...; else echo "test-cli: Go toolchain not found - skipping CLI tests (release CI runs them via actions/setup-go)"; fi

lint: ## Lint backend, vet the CLI, and typecheck the cockpit
	$(UV) run ruff check backend
	@if command -v go >/dev/null 2>&1; then cd cli && go vet ./...; else echo "lint: Go toolchain not found - skipping CLI vet (release CI runs it via actions/setup-go)"; fi
	cd cockpit && pnpm typecheck

demo: ## Fire a demo run at a locally running backend
	./scripts/demo.sh

smoke: ## Run the end-to-end backend smoke test
	$(UV) run python scripts/smoke_backend.py

sandbox-check: ## Verify the sandbox network blocks public egress
	./scripts/verify_sandbox.sh

reset: cli ## Delete generated .openfactory/ state and OpenFactory Docker artifacts
	$(CLI) reset

status: cli ## Show stack health and pending decisions
	$(CLI) status

doctor: cli ## Diagnose prerequisites and configuration
	$(CLI) doctor
