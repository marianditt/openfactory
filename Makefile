SHELL := /bin/bash
UV ?= uv
STATE_DIR ?= .openfactory
COMPOSE ?= env OPENFACTORY_STATE_DIR=$(abspath $(STATE_DIR)) docker compose -f $(if $(wildcard $(STATE_DIR)/compose.yaml),$(STATE_DIR)/compose.yaml,compose.yaml) --project-directory .
CLI ?= ./bin/openfactory

.PHONY: help install cli dev-backend dev-cockpit agent-image gate-image quality-image sandbox-images up down logs test test-cli test-tool test-cockpit lint demo smoke sandbox-check reset status doctor

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

install: ## Install backend (uv workspace) and cockpit (pnpm) dependencies
	$(UV) sync --all-packages --all-extras
	cd src/frontend && pnpm install

cli: ## Build the openfactory CLI into ./bin
	cd src/cli && go build -o ../../bin/openfactory ./cmd/openfactory

dev-backend: ## Run the backend on :8000 (the test factory is opt-in: OPENFACTORY_TESTING=1)
	OPENFACTORY_TESTING=$${OPENFACTORY_TESTING:-0} $(UV) run uvicorn openfactory.api.app:app --reload --port 8000

dev-cockpit: ## Run the cockpit dev server on :5173
	cd src/frontend && pnpm dev

agent-image: ## Build the agents' minimal sandbox image
	docker build -t $${OPENFACTORY_AGENT_IMAGE:-openfactory-agent:dev} docker/agent

gate-image: ## Build the checks (gate) toolchain sandbox image
	docker build -t $${OPENFACTORY_CHECKS_IMAGE:-openfactory-gate:dev} docker/checks

quality-image: ## Build the quality gate's analyzer image
	docker build -t $${OPENFACTORY_QUALITY_IMAGE:-openfactory-quality:dev} -f docker/quality/Dockerfile src/backend

sandbox-images: agent-image gate-image quality-image ## Build the sandbox images

up: cli ## Start the full stack (dev: builds from the checkout via the CLI)
	$(CLI) up

down: ## Stop the stack
	$(CLI) down

logs: ## Tail stack logs
	$(COMPOSE) logs -f

test: ## Run every suite: backend pytest, cockpit UI tests, the Go CLI, and the agents' file tool
	$(UV) run pytest src/backend/tests
	$(MAKE) test-cockpit
	$(MAKE) test-cli
	$(MAKE) test-tool

test-cli: ## Run the Go CLI tests
	cd src/cli && go test ./...

test-tool: ## Run the tests of the agents' bulk file tool
	cd docker/agent/bulkfiles && go test ./...

test-cockpit: ## Run the cockpit UI tests (vitest + jsdom)
	cd src/frontend && pnpm test

lint: ## Strict lint for backend, Go (vet + staticcheck), and cockpit (eslint + tsc)
	$(UV) run ruff check src/backend
	cd src/cli && go vet ./... && go run honnef.co/go/tools/cmd/staticcheck@v0.6.1 -checks=all ./...
	cd docker/agent/bulkfiles && go vet ./... && go run honnef.co/go/tools/cmd/staticcheck@v0.6.1 -checks=all ./...
	cd src/frontend && pnpm exec eslint . && pnpm typecheck

demo: ## Fire a demo run at a locally running backend
	./scripts/demo.sh

smoke: ## Run the end-to-end backend smoke test
	$(UV) run python scripts/smoke_backend.py

sandbox-check: ## Verify the agent network blocks egress and the gate network allows it
	./scripts/verify_sandbox.sh

reset: cli ## Delete generated .openfactory/ state and OpenFactory Docker artifacts
	$(CLI) reset

status: cli ## Show stack health and pending decisions
	$(CLI) status

doctor: cli ## Diagnose prerequisites and configuration
	$(CLI) doctor
