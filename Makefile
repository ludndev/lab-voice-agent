# lab-voice-agent — run `make` or `make help` to list commands.
.DEFAULT_GOAL := help
SHELL := /bin/bash
COMPOSE := docker compose -f deploy/docker-compose.yml --env-file .env
# Host mode (make livekit-dev + make dev): LiveKit posts its webhooks to the api on the host.
COMPOSE_HOST := $(COMPOSE) -f deploy/docker-compose.host.yml
COMPOSE_LOCAL := $(COMPOSE) -f deploy/docker-compose.local-models.yml --profile local-models
UV := uv --directory backend run
# LiveKit server used by `make dev-agent` (the .env value is the Docker service name).
LIVEKIT_URL ?= ws://localhost:7880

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
	cd admin && pnpm install --frozen-lockfile

env: ## Create .env from .env.example (never overwrites)
	@test -f .env && echo ".env already exists" || (cp .env.example .env && echo ".env created: fill in secrets")

hooks: ## Install pre-commit git hooks
	$(UV) pre-commit install --config ../.pre-commit-config.yaml

##@ Develop
.PHONY: dev dev-api dev-agent dev-admin
dev: ## Run API + agent (auto-reload) + admin (next dev) on the host (LiveKit: make livekit-dev)
	$(MAKE) -j3 dev-api dev-agent dev-admin

dev-api: ## Run the API with auto-reload
	API_RELOAD=1 $(UV) voicelab-api

dev-agent: ## Run the LiveKit agent worker in dev mode (LIVEKIT_URL defaults to ws://localhost:7880; keys from .env)
	LIVEKIT_URL=$(LIVEKIT_URL) $(UV) python -m voicelab.agent.worker dev

dev-admin: ## Run the admin UI with next dev (http://localhost:3000, API on 8000: set apiBaseUrl in admin/public/config.json)
	cd admin && pnpm dev

##@ Database
.PHONY: migrate
migrate: ## Apply Alembic migrations (alembic upgrade head, DATABASE_URL from .env)
	$(UV) alembic upgrade head

##@ Quality
.PHONY: test test-admin lint lint-backend format typecheck check secrets pre-commit
test: ## Run backend tests
	$(UV) pytest -q

lint-backend: ## Lint backend and scripts (ruff)
	$(UV) ruff check . ../scripts && $(UV) ruff format --check . ../scripts

test-admin: ## Run the admin unit tests (vitest)
	cd admin && pnpm test

lint: lint-backend ## Lint backend (ruff) and admin (eslint, tsc)
	cd admin && pnpm lint && pnpm typecheck

format: ## Auto-format backend code
	$(UV) ruff check --fix . && $(UV) ruff format .

typecheck: ## Type-check backend (pyright)
	$(UV) pyright

check: lint typecheck test test-admin openapi-check secrets ## Everything CI runs (lint, types, tests, openapi, secrets)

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

regen: ## Regenerate all generated contract files: openapi.json, then the TypeScript client (after a rebase)
	$(MAKE) openapi
	$(MAKE) gen-api

gen-api: ## Regenerate admin/src/api/schema.d.ts from openapi.json (openapi-typescript)
	cd admin && pnpm gen:api

##@ Admin UI
.PHONY: build-admin
build-admin: ## Build the static admin export (admin/out), served by the API on /admin/ and /join/
	cd admin && pnpm build

##@ Docker
.PHONY: livekit-dev build up down logs ps smoke check-images up-local down-local pull-models check-env
check-env:
	@test -f .env || { echo "ERROR: .env is missing. Run 'make env', then fill in the secrets (see docs/docker.md)."; exit 1; }

livekit-dev: check-env ## Start only LiveKit for host mode (make dev): webhooks go to the api on the host
	$(COMPOSE_HOST) up -d --wait livekit

build: check-env ## Build the api and agent images (the agent image downloads about 460 MB of models)
	$(COMPOSE) build api agent

up: check-env ## Start livekit + agent + api, wait until healthy (builds missing images)
	$(COMPOSE) up -d --build --wait

down: check-env ## Stop the containers (the database volume is kept)
	$(COMPOSE) down

logs: check-env ## Tail logs of all services
	$(COMPOSE) logs -f --tail=100

ps: check-env ## Show service status
	$(COMPOSE) ps

smoke: ## Isolated check of the stack (own project, ports and volume): healthz, readyz, livekit, agent; then removes it
	bash scripts/smoke_stack.sh

check-images: ## Check the built images (non-root, no secrets, health) and the build context exclusions
	bash scripts/check_context.sh
	bash scripts/check_images.sh

up-local: check-env ## Start with lightweight local models (Ollama, STT, TTS; compose file added by T-060)
	$(COMPOSE_LOCAL) up -d

down-local: check-env ## Stop everything including local models
	$(COMPOSE_LOCAL) down

pull-models: check-env ## Pull the lightweight local LLM into Ollama
	$(COMPOSE_LOCAL) exec ollama ollama pull $${LOCAL_LLM_MODEL:-qwen2.5:1.5b}

##@ Tools
.PHONY: bench slack-spike join-test clean
bench: ## Benchmark LLM/STT/TTS latency, Markdown table (BENCH_ARGS="--target ...", docs/bench.md)
	@if [ -f scripts/bench_latency.py ]; then $(UV) python ../scripts/bench_latency.py --base-dir "$(CURDIR)" $(BENCH_ARGS); else echo "skip (scripts/bench_latency.py not present yet)"; fi

slack-spike: ## Phase 0: run the Slack Calls API spike script (after T-010)
	@if [ -f scripts/slack_spike.py ]; then $(UV) python ../scripts/slack_spike.py; else echo "skip (scripts/slack_spike.py not present yet)"; fi

join-test: ## Phase 0: serve the throwaway join test page on http://localhost:8080 (T-011)
	$(UV) python ../scripts/serve_join_test.py

clean: ## Remove caches and build output
	rm -rf admin/out admin/.next admin/tsconfig.tsbuildinfo backend/.pytest_cache backend/.ruff_cache .ruff_cache
	find backend -name __pycache__ -type d -prune -exec rm -rf {} +
