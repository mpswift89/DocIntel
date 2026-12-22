# Architecture: courier CRM + CargaMesh

```
 macOS app (SwiftUI, CRMKit)            customers' browser
   │  HTTPS, Bearer cms_… (user session)     │  GET /v1/public/track
   ▼                                         ▼
 ┌───────────────────────────── crm-api (FastAPI) ─────────────────────────────┐
 │ /v1/auth  /v1/crm/*  (routers/admin, customers, packages, billing)          │
 │ /v1/ai/*  → proxy to orchestrator (routers/ai)    /v1/public/track          │
 │ agent API /v1/clients /v1/packages /v1/billing-invoices … (main.py)         │
 │                                                                             │
 │ lifecycle.py   fiscal.py ─► dgii/ecf_xml + dgii/signing ─► dgii/gateway ────┼──► DGII e-CF services
 │ accounting.py (606/607/608, IT-1)   printing.py (PDF, QR, labels)           │    (or built-in simulator)
 │ SQLAlchemy + Alembic  ───────────────────────────────────────────► Postgres (SQLite locally)
 └─────────────────────────────────────────────────────────────────────────────┘
   ▲ Bearer CRM_API_KEY + X-Tenant-ID                ▲ ID token / SERVICE_TOKEN
   │                                                 │ (CRM → orchestrator: runs, approvals)
 mcp-crm-read / mcp-crm-write  ◄── MCP ──  orchestrator (agent graph, HITL approvals)
                                             │  BaseLLMRouter, BaseEventBus, BaseVectorStore
                                             ▼
                                        mcp-tariff-kb, Pub/Sub, BigQuery (GCP) / local equivalents
```

## Why it is shaped this way

- **One server, one database, two APIs.** Staff and agents work on the same records, so a package the agents
  register at 2 a.m. is on the Miami screen at 7 a.m. with a guía and tracking events. The **agent API** is a
  narrow, idempotent contract (the adapters depend on it). The **CRM API** is the rich, user-facing surface with
  roles.
- **The Mac app is a thin client.** All rules live on the server (status graph, fiscal rules, permissions,
  delivery gate), so a second client (web, iPad) cannot diverge. CRMKit is a plain Swift package, testable without
  the UI.
- **DGII integration is direct and isolated.**
  - `dgii/` is a pure library: XML, signing, HTTP, simulator.
  - `fiscal.py` is the only module that decides when to allocate, sign, send or void.
  - The gateway is chosen per company (`company_profiles.dgii_environment`). `simulator` runs in-process, so
    development and tests behave like DGII without a certificate.
- **AI with a human in the loop, carrying a real identity.** `/v1/ai/approvals/{id}/decision` records the signed-in
  reviewer as the approver and writes the CRM audit log. The web dashboard signs in with
  the same CRM accounts (`orchestrator/auth.py`): HttpOnly cookie, users pinned to their tenant, same permissions.

## The package journey (statuses)

```
received_mia ─► (prealert_matched ─► invoice_verified ─► classified) ─► valued ─► [awaiting_approval] ─► ready_for_dispatch
      │                                         CargaMesh agents or manual "charges"                         │
      └────────────── on_hold (any Miami step; released back into the flow) ◄────────────────────────────────┤
ready_for_dispatch ─► manifested ─► in_transit ─► arrived_dr ─► in_customs ─► customs_released ─► at_branch ─► delivered
                     (manifest: closed/departed/arrived/in_customs/released/distributed)       └► out_for_delivery ─┘  └► returned
```
The source of truth is `TRANSITIONS` in `crm_api/lifecycle.py`. Customer-visible texts are `PUBLIC_TEXT` (es-DO).

## The money journey

1. **Charge sheet** (`billing_invoices`, USD). Made by the agents' billing step or by "Calcular cargos". It is not
   fiscal.
2. **e-CF** (`fiscal_documents` + `fiscal_lines`, DOP at the day's USD rate).
   - Freight, fuel, handling and insurance are services with 18% ITBIS.
   - Customs duties are passed through as exempt (indicator 4, configurable).
   - Customers with an RNC who ask for crédito fiscal get an **E31**, everyone else an **E32**.
   - An E32 under RD$250,000 is reported through the **RFCE** summary; everything else goes through e-CF reception.
3. **Payments** reduce the balance. **Credit notes (E34)** reduce it fiscally. Delivery is gated on the balance.
4. **Reports:**
   - 607: sales, including e-CF, configurable
   - 606: purchases, from `expenses`
   - 608: voided e-NCFs
   - IT-1 worksheet, AR aging, sales book

## Multi-tenancy

Each courier is a tenant (`tenants`, with rate card, casillero prefix and company profile). Every table carries
`tenant_id`. Users belong to one tenant. The service key may act on any tenant via `X-Tenant-ID`. New couriers are
onboarded with the Backstage template (`backstage/templates/onboard-courier-tenant`) or a `data/tenants/<id>/`
pack, then `crm-admin create-admin`.

## Deployment (GCP)

Cloud Run services per component (`infra/terraform`), Cloud SQL Postgres, Secret Manager (`CRM_API_KEY`,
`CRM_DATA_KEY`, …), and Pub/Sub plus BigQuery for agent events. The CRM service is internet-facing
(`crm_public = true`) behind its own auth, so the Mac app can reach it. See `RUNBOOK.md`.
