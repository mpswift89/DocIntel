# CargaMesh — one entry point for local (Phase 1) and GCP (Phase 2) workflows.
# Native path (default, no Docker needed): make setup && make dev
# Container path: make up

SHELL := /bin/bash
UV ?= uv
TENANT ?= ruta-azul
API ?= http://127.0.0.1:8000
PROFILES ?= local-rules,local-ollama
TF_ENV ?= dev

.DEFAULT_GOAL := help
.PHONY: help setup seed golden dev dev-api up down logs test lint fmt evals bench evals-http demo-batch synthetic-batch \
        reset tf-init tf-validate tf-plan build-web clean crm crm-migrate crm-demo crm-admin dgii-xsd-check indotel-cas prod-up prod-check macos-project \
        macos-build macos-test macos-live-test macos-run macos-icon macos-install macos-dist

help: ## Show targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ------------------------------------------------------------------------------------ setup
setup: ## Install Python workspace (uv) + dashboard deps, generate seed + golden data
	$(UV) sync
	cd web/crm-dashboard && npm install
	@test -f .env || cp .env.example .env
	$(MAKE) seed golden

seed: ## Regenerate synthetic seed data (clients, pre-alertas, invoices, demo batch)
	$(UV) run python data/seed/generate.py

golden: ## Rebuild the golden eval dataset (evals/golden/cases.jsonl)
	$(UV) run python evals/build_golden.py

# ------------------------------------------------------------------------------------ run
dev: ## Run everything natively: crm-api, 3 MCP servers, orchestrator, dashboard (Ctrl-C stops all)
	$(UV) run python scripts/dev.py

dev-api: ## Same as dev without the dashboard
	$(UV) run python scripts/dev.py --no-web

up: ## Run the stack in containers (Postgres + services + dashboard)
	docker compose up --build -d
	@echo "dashboard http://localhost:5173  ·  orchestrator http://localhost:8000/docs"

down: ## Stop containers
	docker compose down

PROD = docker compose -f docker-compose.prod.yml --env-file .env.prod

prod-check: ## Validate .env.prod and the production compose file without starting anything
	$(PROD) config --quiet && echo "production configuration is complete"

prod-up: ## Customer installation on one server with HTTPS (needs .env.prod: see docs/crm/RUNBOOK.md)
	$(PROD) up --build -d

logs: ## Tail container logs
	docker compose logs -f --tail=100

SERVICE_HEADER = -H "X-Service-Token: $${SERVICE_TOKEN:-local-dev-service-token}"

demo-batch: ## Process the 250-scan Miami demo manifest through the running stack
	curl -fsS $(SERVICE_HEADER) -X POST $(API)/v1/batches/demo -H 'Content-Type: application/json' -d '{"tenant_id":"$(TENANT)"}'; echo

synthetic-batch: ## Generate 40 fresh pre-alertas + scans for TENANT and process them
	curl -fsS $(SERVICE_HEADER) -X POST $(API)/v1/batches/synthetic -H 'Content-Type: application/json' -d '{"tenant_id":"$(TENANT)","count":40}'; echo

reset: ## Wipe local runtime state (CRM db, run store, vectors); seed data is kept
	rm -rf data/runtime

# ------------------------------------------------------------------------------------ courier CRM + macOS app
crm: ## Run only the CRM server (port 8100) — what the macOS app connects to
	$(UV) run crm-api

crm-migrate: ## Apply CRM schema migrations (production release step)
	$(UV) run crm-admin migrate

crm-demo: ## Local only: generate a realistic day of CRM activity (intake, manifests, e-CF, payments, expenses)
	$(UV) run crm-admin demo --tenant $(TENANT)

crm-admin: ## Create the first admin of a courier: make crm-admin EMAIL=… NAME=…
	$(UV) run crm-admin create-admin --tenant $(TENANT) --email "$(EMAIL)" --name "$(NAME)"

dgii-xsd-check: ## Compare the vendored DGII schemas with a fresh download: make dgii-xsd-check DIR=~/Downloads/xsd
	$(UV) run python scripts/check_dgii_xsd.py "$(DIR)"

indotel-cas: ## Refresh the bundle of accredited certification entities (DGII_TRUSTED_CA_FILE)
	$(UV) run python scripts/fetch_indotel_cas.py data/dgii/indotel-cas.pem

macos-project: ## Regenerate apps/macos/CargaMeshCRM.xcodeproj from project.yml (XcodeGen)
	cd apps/macos && xcodegen generate

macos-build: macos-project ## Build the macOS app (Release, ad-hoc signed) into apps/macos/build
	cd apps/macos && xcodebuild -project CargaMeshCRM.xcodeproj -scheme CargaMeshCRM -configuration Release \
	  -derivedDataPath build CODE_SIGN_IDENTITY=- CODE_SIGNING_REQUIRED=NO build | tail -1

macos-test: ## CRMKit unit tests (no server)
	cd apps/macos/CRMKit && swift test

macos-live-test: ## CRMKit against a throwaway CRM server with demo data (port 8199)
	./scripts/macos_live_test.sh

macos-dist: macos-project ## Staff build: sandboxed, no local-server button, connects to the company server only
	cd apps/macos && xcodebuild -project CargaMeshCRM.xcodeproj -scheme CargaMeshCRM -configuration Release \
	  -derivedDataPath build-dist CODE_SIGN_IDENTITY=- CODE_SIGNING_REQUIRED=NO \
	  CODE_SIGN_ENTITLEMENTS=CargaMeshCRM/CargaMeshCRM.sandbox.entitlements CRM_LOCAL_STACK_ROOT= build | tail -1
	@echo "apps/macos/build-dist/Build/Products/Release/CargaMesh CRM.app (sign with Developer ID + notarize to ship)"

macos-icon: ## Re-render the app icon (apps/macos/scripts/make_icon.swift) into the asset catalog
	cd apps/macos && swift scripts/make_icon.swift CargaMeshCRM/Assets.xcassets/AppIcon.appiconset

macos-install: macos-build ## Install the app in /Applications (Spotlight, Launchpad, Dock)
	rm -rf "/Applications/CargaMesh CRM.app"
	ditto "apps/macos/build/Build/Products/Release/CargaMesh CRM.app" "/Applications/CargaMesh CRM.app"
	touch "/Applications/CargaMesh CRM.app"
	@echo "Installed: /Applications/CargaMesh CRM.app"

macos-run: macos-build ## Build and open the app (start `make crm` first)
	open "apps/macos/build/Build/Products/Release/CargaMesh CRM.app"

# ------------------------------------------------------------------------------------ quality
test: ## Run the full pytest suite (hermetic: in-process CRM + MCP, no ports, no LLM)
	$(UV) run pytest -q

lint: ## Ruff + TypeScript type-check
	$(UV) run ruff check .
	cd web/crm-dashboard && npx tsc -b

fmt: ## Format Python
	$(UV) run ruff format .

evals: ## Golden-set eval, rules profile, in-process; writes evals/reports/latest.{json,md}
	$(UV) run cargamesh-evals --min-pass-rate 0.95

bench: ## Benchmark routing profiles side by side (needs Ollama for local-ollama)
	$(UV) run cargamesh-evals --compare $(PROFILES)

evals-http: ## Golden-set eval against the running stack (writes eval fixtures into the dev CRM)
	$(UV) run cargamesh-evals --transport http

build-web: ## Production dashboard bundle (set VITE_API_BASE for a remote orchestrator)
	cd web/crm-dashboard && npm run build

# ------------------------------------------------------------------------------------ GCP (Phase 2)
tf-init: ## terraform init for infra/terraform/envs/$(TF_ENV)
	terraform -chdir=infra/terraform/envs/$(TF_ENV) init

tf-validate: ## terraform fmt -check + validate (no cloud calls)
	terraform -chdir=infra/terraform fmt -check -recursive
	terraform -chdir=infra/terraform/envs/$(TF_ENV) init -backend=false -input=false
	terraform -chdir=infra/terraform/envs/$(TF_ENV) validate

tf-plan: ## terraform plan (requires gcloud auth + a project)
	terraform -chdir=infra/terraform/envs/$(TF_ENV) plan

clean: ## Remove caches and build output
	rm -rf .pytest_cache .ruff_cache web/crm-dashboard/dist apps/macos/build apps/macos/build-dist apps/macos/CRMKit/.build
	find . -name __pycache__ -type d -prune -not -path './.venv/*' -exec rm -rf {} +
