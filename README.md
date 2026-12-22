# DocIntel and the AI integrator suite

Working AI systems for couriers, banks and accounting teams in the Dominican Republic, and a Mac app that teaches how
to run them and change them for a customer.

| Project | What it does | Where |
|---|---|---|
| **[DocIntel](#docintel)** | Reads invoices and receipts, checks every value, and sends doubtful ones to a person | this folder |
| **[CargaMesh](#cargamesh)** | Courier CRM with DGII electronic invoicing, a native Mac app and AI agents | [`cargamesh/`](cargamesh) |
| **[Support AI Lab](#support-ai-lab)** | A customer-support assistant (RAG with Qdrant, reranking and an agentic step, plus SQL tools), with a course for software engineers | [`llm-round2-lab/`](llm-round2-lab) |
| **[Integrator Desk](#integrator-desk)** | Mac CRM with guides and 37 solved customer requests, each with its code change | [`integrator-desk/`](integrator-desk) |

All companies, people and documents in this repository are invented. Everything runs on one computer, with a local model
or with no model at all.

![Integrator Desk: a customer request and the exact code change](docs/images/integrator-desk-case.png)

## Status

Working software, tested on synthetic data. It is not certified and it has not run with real customers yet.

| | Checked | Not checked yet |
|---|---|---|
| DocIntel | 207 tests, evaluation on 29 synthetic documents; 73 invented courier invoices with a local `qwen4`: 66 fully right, 1 approved with a wrong value | real documents, a real identity provider, live Claude calls |
| CargaMesh | 167 tests, 50 of 50 evaluation cases, Mac build, Postgres and Docker on Linux | the real DGII service (it uses a simulator until certification), a cloud deployment |
| Support AI Lab | 251 tests, 127 questions with real models | a separate Qdrant server, GPU training. **It has no login: do not put it on the internet** |
| Integrator Desk | 18 tests; all 37 cases proven against the projects | |

---

# DocIntel

A **Document Intelligence & Extraction Pipeline** for invoices and receipts.

- **Digital vs. scanned routing** per page (text layer quality, image coverage, garbled fonts)
- **OpenCV + Tesseract**: blur detection, denoising, background/contrast cleanup, 0/90/180/270
  orientation, deskew, sharpening, low-confidence line re-reads, boxes mapped back to the page
- **Phone photos**: finds the paper on the desk, undoes the perspective, straightens the rows of a curled ticket, and
  reads again any ink that the first pass skipped
- **Dominican courier invoices**: ITBIS per line, exempt lines, several packages on one ticket, RD$ amounts
- **Structured LLM output** (one JSON schema for every provider) with **grounding citations**:
  each value is checked against the line where it is printed, with a bounding box
- **Deterministic math verification** (`Decimal`): line extensions, items → subtotal, line taxes → tax, tax rate,
  total reconciliation, date order
- **Confidence-based routing**: `auto_approved` vs. `needs_review`, with hard/soft reasons and
  escalation to a stronger tier
- **Security for a client**: named API keys with roles, single sign-on tokens (OIDC), an audit log that shows tampering,
  retention periods and erasure
- **FastAPI service** (sync + async jobs + a human review queue), **CLI**, **Docker** with HTTPS, **synthetic messy PDFs**,
  **automated evaluation with safety gates**, and **pytest + GitHub Actions CI**

Providers behind one interface. Switching is a single environment variable:

| `DOCINTEL_LLM_PROVIDER` | Fast tier | Escalation | Cost |
|---|---|---|---|
| `ollama` (default) | local `qwen4`, no thinking | `qwen4`, thinking `medium` | $0, offline |
| `anthropic` | `claude-haiku-5-5` (effort low) | `claude-sonnet-5-5` (effort medium, server-side refusal fallback) | ~$0.0005/doc fast tier |
| `rules` | regex baseline | none | $0 (CI) |

<img src="docs/images/courier-ticket.jpg" width="330" alt="An invented courier ticket, photographed on a desk">

## Quick start (DocIntel)

```bash
brew install tesseract
uv sync
uv run docintel doctor
uv run docintel synth --set courier                      # 100 Dominican courier invoices: PDF, scans, phone photos
uv run docintel extract data/courier/courier_006_photo.jpg
uv run docintel synth                                    # 29 messy PDFs in several layouts (regression set)
uv run docintel extract data/synthetic/scan_classic_rot90.pdf
uv run docintel eval --gate                              # evaluation + safety gates
uv run pytest
uv run docintel serve                                    # http://127.0.0.1:8000/docs
```

Claude: run `ant auth login` (or set `ANTHROPIC_API_KEY`), then
`uv run docintel --provider anthropic extract file.pdf`.

## Results (29 synthetic documents, M4 Max)

| | ollama qwen4 | rules baseline |
|---|---|---|
| Wrong documents auto-approved | **0** | **0** |
| Defective documents sent to review | **4/4** | **4/4** |
| Field accuracy | 1.000 | 0.973 |
| Straight-through rate (clean docs) | 0.96 | 0.68 |
| Latency p50 | 10.7 s | 0.95 s |

These are synthetic documents. Confirm the thresholds on labelled real documents before
production (see the tutorial, §20.4).

## Installing it for a client

```bash
uv run docintel key --name erp --role uploader   # prints a key and the DOCINTEL_API_KEYS entry for .env
docker compose up -d                             # HTTPS: DOCINTEL_DOMAIN=… docker compose --profile https up -d
```

Named keys with roles, single sign-on tokens, an append-only audit log, retention and erasure are explained in
**[docs/SECURITY.md](docs/SECURITY.md)**, together with what a bank still needs from people.

## Documentation

**[docs/DEMO.md](docs/DEMO.md)** is a 10-minute demo for a Dominican courier.

**[docs/TUTORIAL.md](docs/TUTORIAL.md)** is the full developer tutorial: architecture, every
stage and why it works the way it does, the providers, API, evaluation and CI, and recipes
for adding fields, math rules, providers, languages, and for tuning thresholds.

---

# CargaMesh

A platform for Dominican couriers (*couriers de casilleros*), from the scan in the Miami warehouse to the paid invoice.
Details: [`cargamesh/README.md`](cargamesh/README.md).

- **Courier CRM**: customers and casilleros, packages, labels, manifests and flights, customs, branches, delivery, and a
  public tracking page
- **DGII electronic invoicing (e-CF)**: types 31, 32 and 34, digital signature, QR, credit notes, and work during a DGII
  outage. It receives e-CF from suppliers too, and staff approve or reject them
- **Accounting**: payments, expenses, receivables, the 606, 607 and 608 files and an IT-1 worksheet
- **AI agents**: match pre-alerts, read invoices, classify tariffs, check restricted goods, calculate duties and prices.
  A person approves the risky ones
- **Three ways in**: a native Mac app in Spanish, a web dashboard, and an API. Users have roles, and each courier sees only
  its own data
- **Installation**: `docker-compose.prod.yml` with HTTPS and Postgres, and Terraform for Google Cloud

```bash
cd cargamesh
make setup
make dev              # server, agents and dashboard on http://127.0.0.1:5173
make macos-install    # the Mac app (needs Xcode and xcodegen)
```

> The customs figures only model the shape of the problem. They are not legal or customs advice.

# Support AI Lab

A support assistant for an invented courier, in plain Python without LangChain, to learn by breaking it and measuring.
Details: [`llm-round2-lab/README.md`](llm-round2-lab/README.md).

- **Answers with sources**: Qdrant and keyword search, a neural reranker, and a check that each claim comes from a document
- **An agentic step**: when the search is weak, the question is rewritten and searched once more
- **Results you can check**: on 79 test questions, the needed passages found went from 68% (keywords) to 97% (everything on). Intervals, RAGAS scores and
  what did *not* help are in [`BENCHMARKS.md`](llm-round2-lab/BENCHMARKS.md)
- **A course**: [`LEARN.md`](llm-round2-lab/LEARN.md), twelve modules from software engineer to AI engineer
- **Live data**: package status and balances come from SQL tools, not from the model's memory
- **Safety**: prompt-injection guards, refusal rules, and hiding of personal data
- **Measurement**: 34 offline and 127 full questions, comparison of runs case by case, and prompt A/B tests
- **12 guided labs** in [`EXPERIMENTS.md`](llm-round2-lab/EXPERIMENTS.md), including a small fine-tuning run

```bash
cd llm-round2-lab
make setup seed ingest
make dev              # http://localhost:5173, no key and no cost in mock mode
make setup-rag ingest-pro dev-pro   # the complete stack with real models, see its README
```

# Integrator Desk

A Mac app for the person who sells and maintains these systems.
Details: [`integrator-desk/README.md`](integrator-desk/README.md).

- **CRM**: customers, and a request board (New → Scoping → Building → Testing → Delivered) with checklists, notes and due
  dates. The data stays on your Mac
- **37 solved requests**: the customer's message, what to ask first, the exact change, a test, and the reply to send
- **Every case is proven**: a program checks that the test fails before the change, passes after it, and that the project's
  complete test suite still passes
- **Practice copies**: solve a case in a private copy, run its checks, and compare with the solution
- **13 guides** for users (Spanish and English) and developers
- **Search** in cases, code, guides, customers and notes, with or without accents

```bash
brew install xcodegen uv
cd integrator-desk
make run              # builds, installs in /Applications and opens it (macOS 15, Xcode)
```

![Integrator Desk: running the checks of a practice copy](docs/images/integrator-desk-practice.png)
