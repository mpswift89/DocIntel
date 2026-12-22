.DEFAULT_GOAL := help
.PHONY: help setup setup-semantic setup-train dev api ui seed ingest ask test lint typecheck ui-build check \
        eval eval-modified compare ab setup-rag dev-pro ingest-pro ask-pro eval-pro bench ragas lab-check lab-docs finetune-data finetune-dryrun finetune-smoke finetune-compare docker

LABEL ?= run
A ?= previous
B ?= latest
Q ?= How much is the late fee?
PORT ?= 8000
API = uv run --no-sync uvicorn app.api.main:app --port $(PORT) --reload --reload-dir app --reload-dir configs --reload-include '*.yaml'

help:            ## show this list
	@grep -hE '^[a-z-]+: .*##' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

setup:           ## install Python and frontend dependencies
	uv sync --inexact
	cd frontend && npm ci

setup-semantic:  ## add real embeddings and the cross-encoder (downloads torch)
	uv sync --inexact --extra semantic

setup-rag:       ## everything for configs/pro.yaml: Qdrant client, real embeddings, reranker, RAGAS
	uv sync --inexact --extra rag

setup-train:     ## add transformers, peft and trl for real LoRA training
	uv sync --inexact --extra train

# --- run ---
dev: frontend/node_modules  ## API on :8000 and UI on :5173, both reload on save
	@trap 'trap - INT TERM EXIT; kill 0' INT TERM EXIT; \
	$(API) & (cd frontend && npm run dev -- --clearScreen false) & wait

api:             ## only the API
	$(API)

ui: frontend/node_modules   ## only the UI
	cd frontend && npm run dev

frontend/node_modules: frontend/package-lock.json
	cd frontend && npm ci
	@touch $@

seed:            ## recreate the courier database
	uv run --no-sync python -m app.tools.seed_db

ingest:          ## rebuild data/index from data/docs
	uv run --no-sync python -m app.rag.ingest

ask:             ## ask one question: make ask Q="Where is AWB-9941-SDQ?"
	@uv run --no-sync python -m app.pipeline "$(Q)"

# --- the complete RAG stack: Qdrant, real embeddings, neural reranker, rewrite step (needs setup-rag) ---
%-pro: export LAB_CONFIG = configs/pro.yaml
bench ragas: export LAB_CONFIG = configs/pro.yaml

dev-pro: dev     ## `make dev` with configs/pro.yaml

ingest-pro: ingest ## rebuild data/index_pro, and publish it when QDRANT_URL is set

ask-pro: ask     ## make ask-pro Q="Mi caja llegó rota"

eval-pro: eval   ## the 127 questions of gold_pro.jsonl through the complete pipeline

SPLIT ?= test
bench:           ## keyword vs vector vs hybrid vs reranker vs rewrite -> BENCHMARKS.md (SPLIT=dev only prints)
	uv run --no-sync python -m app.eval.retrieval_bench --split $(SPLIT) $(if $(filter test,$(SPLIT)),--write,--misses)

ragas:           ## RAGAS with the model of your .env as the judge -> BENCHMARKS.md
	uv run --no-sync python -m app.eval.ragas_eval --write

# --- check ---
test:            ## offline tests
	uv run --no-sync pytest -q

lint:
	uv run --no-sync ruff check app tests labs
	uv run --no-sync ruff format --check app tests labs

typecheck:
	uv run --no-sync mypy

ui-build: frontend/node_modules
	cd frontend && npm run build

check: lint typecheck test ui-build lab-check  ## everything

# --- evaluate ---
eval:            ## run the gold set: make eval LABEL=before
	uv run --no-sync python -m app.eval.runner --label $(LABEL)

eval-modified:   ## run the gold set with configs/modified.yaml
	uv run --no-sync python -m app.eval.runner --config configs/modified.yaml --label modified

compare:         ## diff two reports: make compare A=before B=after (default: the last two)
	uv run --no-sync python -m app.eval.runner --compare $(A) $(B)

ab:              ## compare two prompts on the whole gold set
	uv run --no-sync python -m app.prompting.ab_runner v1_minimal v4_cot_rubric

# --- labs ---
lab-check:       ## apply every lab from EXPERIMENTS.md to a temp copy and check its hypothesis
	uv run --no-sync python labs/check.py

lab-docs:        ## refresh line numbers and measured results in EXPERIMENTS.md
	uv run --no-sync python labs/check.py --write

# --- fine-tuning ---
finetune-data:   ## build and validate the SFT and DPO datasets
	uv run --no-sync python -m app.finetuning.dataset_builder

finetune-dryrun: ## parameter count, memory estimate and rendered example, on CPU
	uv run --no-sync python -m app.finetuning.train_lora --dry-run

finetune-smoke:  ## real LoRA training of a 135M model on a laptop (needs setup-train)
	uv run --no-sync python -m app.finetuning.train_lora --config configs/lora_smoke.yaml

finetune-compare: ## prompting vs RAG vs SQL vs fine-tuning
	uv run --no-sync python -m app.finetuning.compare_baseline

docker:          ## build and start the container on :8000
	docker compose up --build
