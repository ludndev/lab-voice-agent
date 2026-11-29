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
.PHONY: install install-backend env hooks
install-backend: ## Install backend dependencies only (uv)
	uv --directory backend sync --frozen

install: install-backend ## Install backend (uv) and admin (pnpm) dependencies
	@if [ -f admin/package.json ]; then cd admin && pnpm install --frozen-lockfile; else echo "skip admin install (admin/ not present yet)"; fi

env: ## Create .env from .env.example (never overwrites)
	@test -f .env && echo ".env already exists" || (cp .env.example .env && echo ".env created: fill in secrets")

hooks: ## Install pre-commit git hooks
	$(UV) pre-commit install --config ../.pre-commit-config.yaml

##@ Develop
.PHONY: dev dev-api dev-agent dev-admin
dev: ## Run API + agent (auto-reload) + admin (next dev) together
	$(MAKE) -j3 dev-api dev-agent dev-admin

dev-api: ## Run the API with auto-reload
	API_RELOAD=1 $(UV) voicelab-api

dev-agent: ## Run the LiveKit agent worker in dev mode (after T-033)
	@if [ -f backend/src/voicelab/agent/worker.py ]; then $(UV) python -m voicelab.agent.worker dev; else echo "skip (agent not present yet)"; fi

dev-admin: ## Run the admin UI with next dev (after T-035)
	@if [ -f admin/package.json ]; then cd admin && pnpm dev; else echo "skip (admin/ not present yet)"; fi

##@ Database
.PHONY: migrate
migrate: ## Apply Alembic migrations (alembic upgrade head, DATABASE_URL from .env)
	$(UV) alembic upgrade head

##@ Quality
.PHONY: test lint lint-backend format typecheck check secrets pre-commit
test: ## Run backend tests
	$(UV) pytest -q

lint-backend: ## Lint backend and scripts (ruff)
	$(UV) ruff check . ../scripts && $(UV) ruff format --check . ../scripts

lint: lint-backend ## Lint backend (ruff) and admin (eslint, tsc)
	@if [ -f admin/package.json ]; then cd admin && pnpm lint && pnpm typecheck; else echo "skip admin lint (admin/ not present yet)"; fi

format: ## Auto-format backend code
	$(UV) ruff check --fix . && $(UV) ruff format .

typecheck: ## Type-check backend (pyright)
	$(UV) pyright

check: lint typecheck test openapi-check secrets ## Everything CI runs (lint, types, tests, openapi, secrets)

secrets: ## Scan the full git history for secrets (what CI runs; the default hook only scans staged files)
	$(UV) pre-commit run gitleaks-full --hook-stage manual --all-files --config ../.pre-commit-config.yaml

pre-commit: ## Run all pre-commit hooks on all files
	$(UV) pre-commit run --all-files --config ../.pre-commit-config.yaml

##@ API contract
.PHONY: openapi openapi-check gen-api regen
openapi: ## Export openapi.json at repo root
	@if [ -f scripts/export_openapi.py ]; then $(UV) python ../scripts/export_openapi.py; else echo "skip (scripts/export_openapi.py not present yet)"; fi

openapi-check: ## Fail if openapi.json is stale
	@if [ -f scripts/export_openapi.py ]; then $(UV) python ../scripts/export_openapi.py --check; else echo "skip (scripts/export_openapi.py not present yet)"; fi

regen: openapi ## Regenerate all generated contract files (after a rebase; T-035 adds gen-api)

gen-api: ## Regenerate the TypeScript API client from openapi.json (after T-035)
	@if [ -f admin/package.json ]; then cd admin && pnpm gen:api; else echo "skip (admin/ not present yet)"; fi

##@ Admin UI
.PHONY: build-admin
build-admin: ## Build the static admin export (admin/out) (after T-035)
	@if [ -f admin/package.json ]; then cd admin && pnpm build; else echo "skip (admin/ not present yet)"; fi

##@ Docker
.PHONY: livekit-dev build up down logs ps up-local down-local pull-models
livekit-dev: ## Start only the dev LiveKit server (docker compose)
	@if [ -f deploy/docker-compose.yml ]; then \
		if [ -f .env ]; then $(COMPOSE) up -d livekit; else echo ".env missing: run make env"; exit 1; fi; \
	else echo "skip: deploy/docker-compose.yml not present yet"; fi

build: ## Build Docker images (after T-037)
	@if [ -f deploy/docker-compose.yml ] && [ -f .env ]; then $(COMPOSE) build; else echo "skip: needs deploy/docker-compose.yml (T-037) and .env (make env)"; fi

up: ## Start api + agent + livekit (cloud profile)
	@if [ -f deploy/docker-compose.yml ] && [ -f .env ]; then $(COMPOSE) up -d; else echo "skip: needs deploy/docker-compose.yml (T-037) and .env (make env)"; fi

down: ## Stop all services
	@if [ -f deploy/docker-compose.yml ] && [ -f .env ]; then $(COMPOSE) down; else echo "skip: needs deploy/docker-compose.yml (T-037) and .env (make env)"; fi

logs: ## Tail logs of all services
	@if [ -f deploy/docker-compose.yml ] && [ -f .env ]; then $(COMPOSE) logs -f --tail=100; else echo "skip: needs deploy/docker-compose.yml (T-037) and .env (make env)"; fi

ps: ## Show service status
	@if [ -f deploy/docker-compose.yml ] && [ -f .env ]; then $(COMPOSE) ps; else echo "skip: needs deploy/docker-compose.yml (T-037) and .env (make env)"; fi

up-local: ## Start with lightweight local models (Ollama, STT, TTS)
	@if [ -f deploy/docker-compose.yml ] && [ -f .env ]; then $(COMPOSE_LOCAL) up -d; else echo "skip: needs deploy/docker-compose.yml (T-037) and .env (make env)"; fi

down-local: ## Stop everything including local models
	@if [ -f deploy/docker-compose.yml ] && [ -f .env ]; then $(COMPOSE_LOCAL) down; else echo "skip: needs deploy/docker-compose.yml (T-037) and .env (make env)"; fi

pull-models: ## Pull the lightweight local LLM into Ollama
	@if [ -f deploy/docker-compose.yml ] && [ -f .env ]; then $(COMPOSE_LOCAL) exec ollama ollama pull $${LOCAL_LLM_MODEL:-qwen2.5:1.5b}; else echo "skip: needs deploy/docker-compose.yml (T-037) and .env (make env)"; fi

##@ Tools
.PHONY: bench slack-spike join-test clean
bench: ## Benchmark LLM/STT/TTS latency (cloud vs local) (after T-062)
	@if [ -f scripts/bench_latency.py ]; then $(UV) python ../scripts/bench_latency.py; else echo "skip (scripts/bench_latency.py not present yet)"; fi

slack-spike: ## Phase 0: run the Slack Calls API spike script (after T-010)
	@if [ -f scripts/slack_spike.py ]; then $(UV) python ../scripts/slack_spike.py; else echo "skip (scripts/slack_spike.py not present yet)"; fi

join-test: ## Phase 0: serve the throwaway join test page on http://localhost:8080 (T-011)
	$(UV) python ../scripts/serve_join_test.py

clean: ## Remove caches and build output
	rm -rf admin/out admin/.next backend/.pytest_cache backend/.ruff_cache .ruff_cache
	find backend -name __pycache__ -type d -prune -exec rm -rf {} +
