SHELL := /bin/bash
UV ?= uv
MODEL_CONNECTOR ?= opencode-zen
STATE_DIR ?= .openfactory
COMPOSE ?= docker compose -f $(if $(wildcard $(STATE_DIR)/compose.yaml),$(STATE_DIR)/compose.yaml,compose.yaml) --project-directory .
LITELLM_CONFIG ?= $(STATE_DIR)/docker/litellm/config.yaml

.PHONY: help install dev-backend dev-cockpit sandbox-image up down logs test lint models demo smoke sandbox-check init reset status doctor

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

install: ## Install backend (uv workspace) and cockpit (pnpm) dependencies
	$(UV) sync --all-packages --all-extras
	cd cockpit && pnpm install

dev-backend: ## Run the backend on :8000 (the test factory is opt-in: OPENFACTORY_TESTING=1)
	OPENFACTORY_TESTING=$${OPENFACTORY_TESTING:-0} $(UV) run uvicorn openfactory.api.app:app --reload --port 8000

dev-cockpit: ## Run the cockpit dev server on :5173
	cd cockpit && pnpm dev

sandbox-image: ## Build the sandbox image used for real OpenCode runs
	docker build -t $${OPENFACTORY_SANDBOX_IMAGE:-openfactory-sandbox:dev} -f docker/sandbox/Dockerfile docker/sandbox

models: ## Render the LiteLLM config from the selected model connector
	$(UV) run openfactory models render --connector $(MODEL_CONNECTOR) --output $(LITELLM_CONFIG)

up: models ## Start the full stack with Docker Compose
	$(COMPOSE) up --build

down: ## Stop the stack
	$(COMPOSE) down

logs: ## Tail stack logs
	$(COMPOSE) logs -f

test: ## Run backend tests
	$(UV) run pytest backend/tests

lint: ## Lint backend and typecheck cockpit
	$(UV) run ruff check backend
	cd cockpit && pnpm typecheck

demo: ## Fire a demo run at a locally running backend
	./scripts/demo.sh

smoke: ## Run the end-to-end backend smoke test
	$(UV) run python scripts/smoke_backend.py

sandbox-check: ## Verify the sandbox network blocks public egress
	./scripts/verify_sandbox.sh

init: ## Guided setup: write .openfactory/ manifest, secrets, and gateway config
	$(UV) run openfactory init

reset: ## Delete generated .openfactory/ configuration and data
	$(UV) run openfactory reset

status: ## Show stack health and pending decisions
	$(UV) run openfactory status

doctor: ## Diagnose prerequisites and configuration
	$(UV) run openfactory doctor
