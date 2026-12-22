# AGENTS.md: instructions for AI coding agents

This is the **canonical** guide for any agent working in this repo: Claude Code, Gemini CLI, Google Antigravity,
Codex, Cursor and others. `GEMINI.md`, `CLAUDE.md` and `.agent/rules/` only point here. Keep this file current: if
you change how something works, update the section that describes it **in the same change**.

## What this is

**CargaMesh** is a courier operations platform for Dominican couriers ("couriers de casillero"). Customers buy in
the US and ship to a Miami warehouse. The courier flies the package to the Dominican Republic, clears it through
customs (DGA), and delivers it at a branch or at home. It has two halves that share one database:

| Part | Path | What it does |
|---|---|---|
| **Courier CRM server** | `services/crm-api` | Customers, packages, manifests, DGII e-CF invoicing, payments, expenses, 606/607/608. FastAPI + SQLAlchemy + Alembic. |
| **macOS app** | `apps/macos` | Native SwiftUI client for staff (Miami warehouse, RD branches, cashiers, accounting). `CRMKit` = models + API client. |
| **CargaMesh agents** | `services/orchestrator`, `mcp-servers/*`, `libs/common` | AI pipeline: scan → pre-alert match → invoice check → tariff classification → valuation → human approval → charge sheet. |
| Ops dashboard (web) | `web/crm-dashboard` | React dashboard for the agent runs. |
| Evals | `evals/` | 50 golden cases for the agent pipeline. |
| Infra | `infra/terraform`, `backstage/`, `docker-compose.yml`, `cloudbuild.yaml` | GCP deploy, Backstage catalog + tenant onboarding template. |

Read next, in this order:
1. `docs/crm/ARCHITECTURE.md`: how the pieces fit together.
2. `docs/crm/WORKLOG.md`: what was built, step by step, and what is still open.
3. `docs/dgii/ECF_SPEC_NOTES.md`: **before touching anything fiscal**.
4. `docs/crm/DATA_MODEL.md`, `docs/crm/API.md`, `docs/crm/RUNBOOK.md`, `docs/crm/DEVELOPMENT.md` as needed.

## Commands

```bash
make setup            # uv sync + dashboard deps + seed data (once)
make crm              # CRM server on :8100 (migrates + seeds demo data on first start; APP_ENV=local)
make crm-demo         # add a realistic day of activity through the real API
make dev              # everything: CRM, MCP servers, orchestrator, dashboard
make test             # full Python suite (hermetic, ~15 s)
make lint             # ruff + tsc
make evals            # agent golden set
make macos-test       # CRMKit unit tests
make macos-live-test  # CRMKit against a throwaway server (decodes every endpoint + a write flow)
make macos-run        # build + open the Mac app (needs `make crm`)
make macos-install    # install it in /Applications;  make macos-icon re-renders the icon
make macos-dist       # staff build: sandboxed, no local-server button (sign + notarize to ship)
```

The demo sign-ins (`*@<tenant>.example.com`) and their shared password are in `data/seed/crm_demo.json`. They exist
**only** with `APP_ENV=local`.

**One-click local mode.** The dev build of the Mac app knows the repo path (Info.plist `CRMLocalStackRoot`).
Its welcome screen button does the following:
1. starts the API stack (`scripts/dev.py --no-web`) as a child process, logging to
   `data/runtime/mac-app-stack.log`;
2. signs in **without a password** through `POST /v1/auth/local-session`;
3. stops the stack when the app quits.

That endpoint answers only when `APP_ENV=local`, `CRM_LOCAL_AUTOLOGIN` is true **and** the caller is on loopback.
Everywhere else it returns 404, and tests cover both cases. Never relax those guards. A local SQLite database from
before migrations is moved aside (`crm.db.pre-migrations-*.bak`), never deleted. A non-local database is never
touched.

## Invariants: do not break these

1. **Adapters only in the agents.** The orchestrator and agents never touch storage, queues or the CRM database
   directly. They go through `BaseCRMAdapter`, `BaseEventBus`, `BaseVectorStore`, `BaseSecretProvider` and
   `BaseLLMRouter` (`libs/common`). The CRM server is the only thing that opens the CRM database.
2. **The agent API is a contract.** `/v1/clients`, `/v1/packages`, `/v1/billing-invoices`, … (in
   `crm_api/main.py`) are what `LocalMockCRMAdapter` and the MCP servers call. Change them only together with
   `libs/common/src/cargamesh_common/crm.py` and their tests. Agents may move packages only through the **Miami**
   statuses. DR statuses belong to manifests and staff.
3. **Package status changes go through `lifecycle.transition()`**, which validates the move and writes a tracking
   event (the customer sees the `public` ones). The only exception is the legacy agent endpoints in `main.py`.
   They set Miami statuses themselves but still call `record_event`. Don't add new direct assignments.
4. **Money is `Decimal`** (`NUMERIC(16,2)`). JSON carries money as 2-decimal strings. Never use `float` for DOP.
   (The agents' USD fields are floats for historical reasons; convert at the boundary, as `fiscal.py` does.)
5. **Fiscal documents are immutable once signed.** Corrections are credit notes (E34). Only signed-but-unsent,
   rejected or draft documents can be voided, and voided e-NCFs go to the 608. Never edit `signed_xml`, `encf`
   or totals of a signed document. e-NCF sequences are allocated only from DGII-authorized ranges
   (`ncf_ranges`, row-locked).
6. **DGII rules live in `crm_api/dgii/` and are cited.** Each rule should point to the official document it comes
   from (see `ECF_SPEC_NOTES.md`). If you are not sure about a DGII rule, record it as an *open question* in that
   file. Don't guess silently. The simulator (`gateway.DgiiSimulator`) must reject what DGII would reject.
7. **Schema changes need an Alembic migration** (`docs/crm/DEVELOPMENT.md` → "Changing the schema"). Tests run
   through the migrations, so a model change without one fails the suite.
8. **Permissions are enforced on the server** (`deps.require`). The Mac app only hides what would fail. Every new
   endpoint declares its permission. Users are pinned to their tenant.
9. **No real personal or fiscal data anywhere in the repo.** Fixtures use `example.com`, `555` phone numbers,
   RNCs that start with `9`, and names ending in `(demo)`. Certificates in tests are generated
   (`make_test_p12`) and marked *NOT VALID FOR DGII*. A test certificate is refused in real DGII environments.
10. **Secrets** come from the secret provider (env locally, Secret Manager on GCP): `CRM_API_KEY`, `CRM_DATA_KEY`
    (encrypts the company's .p12; any long random string works), `SERVICE_TOKEN` (local service auth; on GCP the
    CRM calls the orchestrator with a Google ID token instead). Never commit them or log them.

## Conventions

- Python 3.13, uv workspace, ruff (line length 120). FastAPI routers live in `crm_api/routers/`, business logic in
  plain modules (`fiscal.py`, `accounting.py`, `lifecycle.py`), and serializers and inputs in `schemas.py`.
- Swift 6, macOS 15+, SwiftUI with `@Observable`. Views call the server only through `AppState.run { client in … }`,
  which surfaces errors and signs out on 401. JSON is decoded with `.convertFromSnakeCase`. **Watch keys with
  digits:** `include_ecf_in_607` needs explicit keys when encoding (see `CompanyBody`).
- UI text is Spanish (es-DO); code, comments and docs are English.
- Regenerate the Xcode project with `make macos-project`. Never edit the `.xcodeproj`, which is git-ignored.

## Definition of done for a change

- [ ] `make lint` and `make test` pass. If you touched Swift: `make macos-test`, `make macos-build`, and
      `make macos-live-test` if you touched API shapes.
- [ ] New behaviour has a test (server: `services/crm-api/tests/`; Swift: `apps/macos/CRMKit/Tests/`).
- [ ] Docs updated: `API.md` for endpoints, `DATA_MODEL.md` for tables, `ECF_SPEC_NOTES.md` for DGII rules.
- [ ] **A `docs/crm/WORKLOG.md` entry**: date, what changed, why, how you verified it, what is still open.
      Write it for the next agent, who has none of your context.
