# CargaMesh

A multi-tenant AI operations platform for Dominican Republic courier companies (*couriers de casilleros*).
It takes a package from the Miami warehouse scan through billing:

**warehouse scan → consignee / casillero → pre-alerta match → invoice verification (clean or messy OCR) →
tariff classification (hybrid RAG) → compliance (restricted, prohibited, commercial quantity, split shipments) →
customs valuation & DR duties → courier billing (NCF) → human approval when needed → CRM write → client notification (es-DO)**

> **Synthetic data, illustrative rules.** Every client, merchant, tenant and invoice is generated
> (`@example.com`, 555 phone numbers, names marked "(demo)"). The DR customs figures in
> `data/seed/tariff_rules.json` (de minimis US$200, arancel by category, ISC, 18% ITBIS, and so on) only
> model the shape of the problem. They are **not legal or customs advice**, and the rules file says so in its `disclaimer`.

## Courier CRM + macOS app

Besides the agents, CargaMesh includes a full **courier CRM** that staff use from a native **macOS app**. It covers:
- customers with casilleros and fiscal data;
- packages, with tracking, supplier, purchase date, real and volumetric weight, and declared, invoice and customs
  values;
- Miami intake and labels, manifests and flights, DGA customs and branches, delivery, and a public tracking page;
- **DGII electronic invoicing**: e-CF E31/E32/E34, XMLDSig signing, reception or RFCE, status polling, an 80 mm
  printed ticket with QR, and contingency. A built-in DGII simulator is used until certification.
- payments, expenses, and **606/607/608** TXT exports plus an IT-1 worksheet.

The agents write to the same database, so "Procesar con CargaMesh" at Miami intake hands a package to the AI
pipeline, and its approvals show up in the app.

```bash
make macos-install  # build the Mac app and put it in /Applications (Xcode 16+, `brew install xcodegen`)
# open "CargaMesh CRM" → "Iniciar CRM local y entrar": it starts the local server + CargaMesh and signs you in
make crm            # or run only the CRM server on :8100 yourself (demo sign-ins in data/seed/crm_demo.json)
make macos-install  # put "CargaMesh CRM" in /Applications (Spotlight / Launchpad / Dock)
```

Start with [`AGENTS.md`](AGENTS.md), then `docs/crm/`: [architecture](docs/crm/ARCHITECTURE.md),
[data model](docs/crm/DATA_MODEL.md), [API](docs/crm/API.md), [runbook incl. DGII certification](docs/crm/RUNBOOK.md),
[development](docs/crm/DEVELOPMENT.md), [work log](docs/crm/WORKLOG.md), and the DGII notes in
[`docs/dgii/ECF_SPEC_NOTES.md`](docs/dgii/ECF_SPEC_NOTES.md).

## Quick start (Phase 1: local, zero cloud spend)

```bash
make setup      # uv sync, npm install, .env, seed data + golden dataset
make dev        # crm-api, 3 MCP servers, orchestrator and dashboard as native processes
open http://127.0.0.1:5173
```

From the dashboard, open **Batch ingest → Demo manifest → Process**. That sends 250 Miami scans through the agents.
Watch the live feed, open runs to see their trajectory, and clear the **Approvals** queue.

| Command | What it does |
|---|---|
| `make test` | 167 tests, hermetic: in-process CRM, DGII simulator, real MCP protocol, no ports, no LLM. About 25 s. |
| `make macos-test` / `make macos-live-test` | CRMKit unit tests / CRMKit against a throwaway CRM server |
| `make evals` | 50-case golden set through the full pipeline; fails below 95%; writes `evals/reports/latest.{json,md}` |
| `make bench` | Same cases, `local-rules` vs `local-ollama` side by side (needs Ollama) |
| `make evals-http` | Golden set against the running stack (writes eval fixtures into the dev CRM) |
| `make up` / `make down` | Container path: Postgres + one container per service + nginx dashboard |
| `make lint` | ruff + `tsc` |
| `make tf-validate` | `terraform fmt -check` + `validate` (needs Terraform) |

`make dev` needs only `uv` and Node 22. Docker is optional (`make up`), and so is Ollama (`LLM_PROFILE=local-ollama`).

## Architecture

```
                         ┌─────────────── web/crm-dashboard (React, TS, Vite, Tailwind, React Flow) ───────────────┐
                         │ ops KPIs · live feed (WebSocket) · run trajectory (SSE) · approvals · CRM · copilot · evals│
                         └──────────────────────────────────────┬─────────────────────────────────────────────────┘
                                                                │ /api (HTTP · SSE · WS)
┌──────────────────────────────────── services/orchestrator (FastAPI) ───────────────────────────────────────────────┐
│ Engine: checkpointed agent graph, one run per scan, HITL interrupt/resume, idempotent writes                         │
│   intake → prealert_match → invoice_verify → tariff_classify → compliance → valuation → billing_quote → review_gate │
│   → crm_commit → notify_client   (any → hold)                                                                       │
│ BatchService ─ BaseEventBus (memory | Pub/Sub)     EventHub → SSE/WS + "run.events" topic                           │
│ BaseLLMRouter (rules ▸ Ollama ▸ rules | rules ▸ Gemini flash ▸ pro)   Ops copilot: Google ADK multi-agent           │
│ ToolGateway: MCP Streamable HTTP (or in-process for tests/evals)                                                    │
└───────────────┬────────────────────────────────┬─────────────────────────────────────┬─────────────────────────────┘
        mcp-crm-read (8101)            mcp-crm-write (8102)                     mcp-tariff-kb (8103)
        10 read tools                  guarded, idempotent writes               hybrid RAG + duty/billing quotes
                │                      HITL token check (defense in depth)      BaseVectorStore (local | BigQuery)
                └──────────────┬───────────────┘
                        BaseCRMAdapter (local_mock | generic_rest_crm)
                                │
                     services/crm-api (8100): demo courier CRM (SQLite | Postgres)
```

### Swappable boundaries (never hard-coded in agents or the orchestrator)

| Interface | Local (`APP_ENV=local`) | GCP (`APP_ENV=gcp`) | Selected by |
|---|---|---|---|
| `BaseCRMAdapter` | `local_mock` → crm-api | `generic_rest_crm` → any REST CRM via a YAML mapping | `CRM_ADAPTER` |
| `BaseEventBus` | in-memory queues, retries, dead letters | Pub/Sub (push subscription → `/internal/pubsub/push`, OIDC-verified) | `APP_ENV` / `EVENT_BUS` |
| `BaseVectorStore` | JSON + hashing embedder (or Ollama embeddings) | BigQuery + `VECTOR_SEARCH`, Vertex embeddings | `APP_ENV` / `VECTOR_STORE` |
| `BaseSecretProvider` | env vars with dev defaults | Secret Manager | `APP_ENV` / `SECRET_PROVIDER` |
| `BaseLLMRouter` | `local-rules`, `local-ollama`, `local-ollama-first` | `gcp-vertex` | `LLM_PROFILE` |

The libs live in `libs/common/src/cargamesh_common`. Agents receive tools and an LLM router through `NodeContext`
and never import a CRM, queue or store. The CRM-adapter contract test runs the same package lifecycle through both
adapters, with `generic_rest_crm` driven only by `data/seed/crm_mappings/cargamesh_crm_api.yaml`.

### Design decisions worth knowing

- **LLMs extract, code computes.** Models return invoice fields or a category. Customs value, duties, freight, ITBIS
  and totals come from `Decimal` code (`pricing.py`) and are checked against hand calculations in the tests.
  An LLM's self-reported confidence can only *lower* the computed confidence. The benchmark found Ollama giving
  0.75 to an invoice with no line items, so structural checks now cap it.
- **Router cascade with confidence gates.** Deterministic extractors run first and win when they are confident.
  Low-confidence work escalates (Ollama locally, Gemini flash then pro on GCP). Every model output is
  schema-validated, and cost and latency are recorded on every step.
- **Human in the loop that can't be bypassed.** On approval the orchestrator mints an HMAC token per CRM write,
  bound to the tenant, package, action, approver, expiry and the SHA-256 of the exact payload. `mcp-crm-write`
  re-runs the same policy and refuses guarded writes without a valid token. A test calls the write server directly
  to prove it. crm-api validates its own inputs too (for example, hold reasons).
- **Idempotency end to end.** Keys are `run_id:action:payload-digest`. crm-api stores responses per (tenant, key),
  replays them, and returns 409 if a key is reused with a different body. Bus redelivery and retries never
  double-bill (tested).
- **Checkpoints.** The run state is saved after every node. A failed run retries from its last checkpoint, and an
  approved run resumes at `review_gate`, or at `valuation` when the reviewer overrode the customs value.

## Evals

`evals/golden/cases.jsonl` holds 50 hand-built edge cases (`evals/build_golden.py`). Each case has its own CRM
fixtures, a warehouse scan, the expected outcome and the reviewer decision to replay. Coverage includes:
- the de minimis boundary ($200.00 vs $200.01) and EUR invoices crossing it
- OCR decimal commas, totals-only invoices, split-line receipts, coupons
- messy labels and wrong-client pre-alertas
- restricted, prohibited (including hidden in mixed orders) and commercial quantity
- split shipments, with negative controls
- volumetric weight and the three tenants' rate cards
- reject and override flows

Money expectations come from an **independent oracle** inside the builder, not from the pricing code. A test
checks that the two agree.

Latest benchmark (in-process, Apple Silicon, `qwen4` on Ollama):

| profile | pass | HITL precision | HITL recall | straight-through | p50 | p95 |
|---|---|---|---|---|---|---|
| local-rules | 50/50 | 100% | 100% | 56% | 18 ms | 26 ms |
| local-ollama | 50/50 | 100% | 100% | 56% | 828 ms | 1.9 s |

The demo batch runs 250 scans in about 4 s in-process, or about 86 ms per run over real HTTP+MCP. The dashboard's
**Evals** page reads `evals/reports/latest.json` and `benchmark.json`.

## Phase 2: GCP

`infra/terraform` contains these modules:
- `cloud_run_service`, used 6×
- `pubsub`: ingest push subscription with OIDC and dead letters, plus a `run.events` → BigQuery subscription
- `bigquery`: events table, tariff KB table and vector index
- `iam`: one least-privilege SA per workload
- `secrets`
- `cloudsql`: optional Postgres for the CRM and run store

`envs/dev` wires them together. `cloudbuild.yaml` runs lint, tests and the eval gate, then builds the images
(one shared `Dockerfile` parameterized by workspace package), pushes them and rolls out Cloud Run revisions.
Terraform owns configuration and Cloud Build owns images.

```bash
cd infra/terraform/envs/dev && cp terraform.tfvars.example terraform.tfvars   # set project_id
terraform init && terraform apply                                             # placeholder images first
gcloud builds submit --config cloudbuild.yaml ../../../..                     # real images
```

To connect a courier's existing CRM, set `crm_adapter = "generic_rest_crm"`, `external_crm_url`, and a mapping
modeled on `data/seed/crm_mappings/example_vendor_crm.yaml`.

## Backstage

`backstage/catalog-info.yaml` describes the System, its Components, APIs and Resources. `mcp-registry.yaml` lists
the three MCP servers as `type: mcp` APIs. The **Onboard Courier Tenant** scaffolder template renders a tenant pack
(`data/tenants/<id>/tenant.json`: tenant, rate card and CRM choice) and opens a PR. The loaders merge tenant packs,
and crm-api upserts new tenants on startup. A test renders the skeleton exactly as Backstage would and checks that
the new tenant is served; duplicate casillero prefixes are refused.

## Repository layout

```
Makefile · docker-compose.yml · Dockerfile · cloudbuild.yaml · .env.example
libs/common/            shared domain, pricing, parsers, policy, HITL, adapters (CRM, bus, vectors, secrets, LLM)
services/orchestrator/  FastAPI, agent graph engine, agents, ADK copilot, batch service, SSE/WS
services/crm-api/       courier CRM server: agent API + CRM API, DGII e-CF, 606/607/608, Alembic, crm-admin CLI
apps/macos/             SwiftUI macOS app (XcodeGen project.yml) + CRMKit Swift package
docs/crm/ · docs/dgii/  architecture, data model, API, runbook, development, work log; DGII spec notes
mcp-servers/            mcp-crm-read · mcp-crm-write · mcp-tariff-kb  (+ tests/)
web/crm-dashboard/      React dashboard
evals/                  golden dataset, builder (oracle), runner/benchmark, reports
data/seed/              synthetic tenants, clients, pre-alertas, invoices (clean + messy), rate cards, tariff rules, KB docs
infra/terraform/        modules/ + envs/dev
backstage/              catalog, MCP registry, tenant onboarding template
scripts/dev.py          native process supervisor used by `make dev`
```

## Known limits

- **DGII:** only the simulator has been exercised. TesteCF/CerteCF need a real certificate, RNC and authorized
  ranges. Generated XML is validated against vendored copies of DGII's schemas; compare them with DGII's current files
  before certification (`make dgii-xsd-check`). Fiscal choices marked *open* in `docs/dgii/ECF_SPEC_NOTES.md` need an
  accountant's review before go-live.
- **Existing local databases** from before migrations: run `make reset`. The CRM refuses to start on an
  un-versioned schema rather than guess.

- **Terraform** passes `validate`, but nothing has been applied to a real GCP project. The container stacks
  (`docker-compose.yml`, `docker-compose.prod.yml`) were run on Linux arm64 with Postgres.
- **Dashboard on another domain:** the session cookie is `SameSite=Strict`, so serve the dashboard through its own
  nginx (`/api` on the same origin). `VITE_API_BASE` pointing at another site will not keep the session.
- MCP tools take `tenant_id` as an argument, and the servers trust the caller (the orchestrator) to scope it. A
  per-tenant token claim would be the next hardening step.
- SSE and WebSocket fan-out is per process. Several orchestrator instances would need a shared hub, for example
  a Pub/Sub subscription per instance. Terraform keeps `min_instances = 1` and session affinity on.
- `make evals-http` writes eval fixtures (casilleros `RA-<nonce>…`) into the running dev CRM.
- The copilot is ADK multi-agent with `local-ollama*` / `gcp-vertex` profiles, and a deterministic intent router under `local-rules`.
- The original specification was cut off after its first section. Everything past the architecture mandate and
  repository layout was built from reasonable defaults.
