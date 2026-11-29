# lab-voice-agent — run `make` or `make help` to list commands.
.DEFAULT_GOAL := help
SHELL := /bin/bash
COMPOSE := docker compose -f deploy/docker-compose.yml --env-file .env
COMPOSE_LOCAL := $(COMPOSE) -f deploy/docker-compose.local-models.yml --profile local-models
UV := uv --directory backend run

##@ Help
.PHONY: help
help: ## Show this help
	@awk 'BEGIN {FS = ":.*##"; printf "\nUsage: make \033[36m<target>\033[0m\n"} \
	/^[a-zA-Z0-9_-]+:.*?##/ { printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2 } \
	/^##@/ { printf "\n\033[1m%s\033[0m\n", substr($$0, 5) }' $(MAKEFILE_LIST)

##@ Setup
.PHONY: install env hooks
install: ## Install backend (uv) and admin (pnpm) dependencies
	uv --directory backend sync --frozen
	@if [ -f admin/package.json ]; then cd admin && pnpm install --frozen-lockfile; else echo "skip admin install (admin/ not present yet)"; fi

env: ## Create .env from .env.example (never overwrites)
	@test -f .env && echo ".env already exists" || (cp .env.example .env && echo ".env created: fill in secrets")

hooks: ## Install pre-commit git hooks
	$(UV) pre-commit install --config ../.pre-commit-config.yaml

##@ Develop
.PHONY: dev dev-api dev-agent dev-admin
dev: ## Run API + agent (auto-reload) + admin (next dev) together
	$(MAKE) -j3 dev-api dev-agent dev-admin

dev-api: ## Run the API with auto-reload (after T-021)
	$(UV) uvicorn voicelab.api.main:app --reload --host 0.0.0.0 --port 8000

dev-agent: ## Run the LiveKit agent worker in dev mode (after T-033)
	$(UV) python -m voicelab.agent.worker dev

dev-admin: ## Run the admin UI with next dev (after T-035)
	@if [ -f admin/package.json ]; then cd admin && pnpm dev; else echo "skip (admin/ not present yet)"; fi

##@ Quality
.PHONY: test lint format typecheck check pre-commit
test: ## Run backend tests
	$(UV) pytest -q

lint: ## Lint backend (ruff) and admin (eslint, tsc)
	$(UV) ruff check . && $(UV) ruff format --check .
	@if [ -f admin/package.json ]; then cd admin && pnpm lint && pnpm typecheck; else echo "skip admin lint (admin/ not present yet)"; fi

format: ## Auto-format backend code
	$(UV) ruff check --fix . && $(UV) ruff format .

typecheck: ## Type-check backend (pyright)
	$(UV) pyright

check: lint typecheck test openapi-check ## Everything CI runs (lint, types, tests, openapi)

pre-commit: ## Run all pre-commit hooks on all files
	$(UV) pre-commit run --all-files --config ../.pre-commit-config.yaml

##@ API contract
.PHONY: openapi openapi-check gen-api
openapi: ## Export openapi.json at repo root
	@if [ -f scripts/export_openapi.py ]; then $(UV) python ../scripts/export_openapi.py; else echo "skip (scripts/export_openapi.py not present yet)"; fi

openapi-check: ## Fail if openapi.json is stale
	@if [ -f scripts/export_openapi.py ]; then $(UV) python ../scripts/export_openapi.py --check; else echo "skip (scripts/export_openapi.py not present yet)"; fi

gen-api: ## Regenerate the TypeScript API client from openapi.json (after T-035)
	@if [ -f admin/package.json ]; then cd admin && pnpm gen:api; else echo "skip (admin/ not present yet)"; fi

##@ Admin UI
.PHONY: build-admin
build-admin: ## Build the static admin export (admin/out) (after T-035)
	@if [ -f admin/package.json ]; then cd admin && pnpm build; else echo "skip (admin/ not present yet)"; fi

##@ Docker
.PHONY: build up down logs ps up-local down-local pull-models
build: ## Build Docker images (after T-037)
	$(COMPOSE) build

up: ## Start api + agent + livekit (cloud profile)
	$(COMPOSE) up -d

down: ## Stop all services
	$(COMPOSE) down

logs: ## Tail logs of all services
	$(COMPOSE) logs -f --tail=100

ps: ## Show service status
	$(COMPOSE) ps

up-local: ## Start with lightweight local models (Ollama, STT, TTS)
	$(COMPOSE_LOCAL) up -d

down-local: ## Stop everything including local models
	$(COMPOSE_LOCAL) down

pull-models: ## Pull the lightweight local LLM into Ollama
	$(COMPOSE_LOCAL) exec ollama ollama pull $${LOCAL_LLM_MODEL:-qwen2.5:1.5b}

##@ Tools
.PHONY: bench slack-spike clean
bench: ## Benchmark LLM/STT/TTS latency (cloud vs local) (after T-062)
	@if [ -f scripts/bench_latency.py ]; then $(UV) python ../scripts/bench_latency.py; else echo "skip (scripts/bench_latency.py not present yet)"; fi

slack-spike: ## Phase 0: run the Slack Calls API spike script (after T-010)
	@if [ -f scripts/slack_spike.py ]; then $(UV) python ../scripts/slack_spike.py; else echo "skip (scripts/slack_spike.py not present yet)"; fi

clean: ## Remove caches and build output
	rm -rf admin/out admin/.next backend/.pytest_cache backend/.ruff_cache .ruff_cache
