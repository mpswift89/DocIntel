---
title: CargaMesh, developer guide
platform: cargamesh
audience: Developer
language: English
order: 32
---
What you need to change CargaMesh safely. The complete references are in the project: `AGENTS.md`, and `ARCHITECTURE`, `DATA_MODEL`, `API`, `DEVELOPMENT` and `RUNBOOK` in `docs/crm/`.

## Run it

```sh
cd ~/AIJOB/cargamesh
make setup            # once
make crm              # CRM server on http://127.0.0.1:8100/docs
make crm-demo         # a realistic day of activity
make dev              # everything: CRM, agents and dashboard on http://127.0.0.1:5173
make macos-install    # build the Mac app and put it in /Applications
```

`make reset` deletes the local data and starts again.

## The map

```
Mac app (SwiftUI) ──────────┐
Web dashboard (React) ──────┤
                            ▼
        services/crm-api  ── the only one that opens the database
                            ▲
services/orchestrator ── mcp-servers ── libs/common (rules, prices, adapters)
```

| I want to change… | Go to |
|---|---|
| Prices, prefix, ITBIS of a courier | `data/seed/rate_cards.json`, or `data/tenants/<id>/tenant.json` for a new one |
| How a charge is calculated | `libs/common/src/cargamesh_common/pricing.py` |
| When a person must approve | `libs/common/src/cargamesh_common/policy.py` |
| Restricted or prohibited products | `data/seed/tariff_rules.json` and `data/seed/tariff_kb/` |
| Tracking number formats | `libs/common/src/cargamesh_common/carriers.py` |
| The path of a package | `services/crm-api/src/crm_api/lifecycle.py` |
| What each role can do | `services/crm-api/src/crm_api/deps.py` |
| Invoices and the DGII | `services/crm-api/src/crm_api/fiscal.py` and `dgii/` |
| 606, 607, 608 | `services/crm-api/src/crm_api/accounting.py` |
| The PDF invoice and the label | `services/crm-api/src/crm_api/printing.py` |
| A screen of the Mac app | `apps/macos/CargaMeshCRM/Views/`, one file per screen |
| The steps of the AI | `services/orchestrator` |

## The rules you must not break

1. **Money is `Decimal`.** Never `float` for pesos. In JSON it is text with two decimals.
2. **A signed e-CF never changes.** Corrections are credit notes.
3. **Status changes go through `lifecycle.transition()`**, which checks the move and writes the event the customer sees.
4. **Permissions are checked on the server.** Hiding a button is a courtesy, not security.
5. **Every query filters by courier**, `t.id`. One courier must never see another's data.
6. **The model extracts, the code calculates.** No total ever comes from a language model.
7. **A fiscal rule has a source.** Write the document in `docs/dgii/ECF_SPEC_NOTES.md`. If you are not sure, write it as an open question.

## Recipe: change a price or a rule

Look for the value in `data/seed` first. Many requests end there. Cases: [CM-02](case:CM-02), [CM-03](case:CM-03), [CM-04](case:CM-04).

The evaluation set in `evals/` has its own separate copy of the price rules, on purpose. When a price changes, change that copy too, and see both agree.

## Recipe: add an endpoint

1. Put it in the router of its area, `services/crm-api/src/crm_api/routers/`.
2. Declare the permission: `Annotated[Principal, Depends(require("invoices.read"))]`.
3. Filter by `t.id`. For writes, call `record_audit`.
4. Add a test in `services/crm-api/tests/`.
5. Run `uv run python scripts/gen_api_doc.py`. A test fails while the document is old.
6. If the Mac app uses it: a method in `CRMKit/APIClient.swift`, a model in `Models.swift`, then `make macos-live-test`.

Cases: [CM-11](case:CM-11), [CM-12](case:CM-12).

## Recipe: add a column

1. Edit `models.py`.
2. Create the Alembic migration, and **read it**. The command is in `docs/crm/DEVELOPMENT.md`.
3. `make test`: every test builds its database with the migrations.
4. Update `docs/crm/DATA_MODEL.md`.

Case: [CM-09](case:CM-09).

## Recipe: a new courier

Case [CM-01](case:CM-01) does it completely. In production, the first administrator is created with `crm-admin create-admin`.

## Check your work

```sh
make lint             # ruff and TypeScript
make test             # Python, about 15 seconds
make evals            # 50 cases through the AI agents, must stay at 95% or more
make macos-test       # the Mac app's core
make macos-live-test  # the Mac app against a temporary server
```

Then add a line to `docs/crm/WORKLOG.md`.

## Release to a customer

On the customer's server, with Docker and `.env.prod` filled in:

```sh
docker compose -f docker-compose.prod.yml --env-file .env.prod exec -T postgres \
  pg_dump -U cargamesh -Fc cargamesh > backup-$(date +%F).dump
git pull && make prod-check && make prod-up
```

Migrations run by themselves when the CRM starts. To go back: the previous version and, if there was a migration, the backup.

**Keep a copy of `CRM_DATA_KEY` in another place.** It protects the company's certificate. Without it, the certificate must be uploaded again.

## What has not been tested

Be honest with customers about this:

- The DGII is a **simulator** until the customer completes the certification. The steps are in `docs/crm/RUNBOOK.md`.
- The compose installation ran on a test server. The Google Cloud one was validated but never deployed.
- The customs figures are illustrative. A customs agent must review them.
