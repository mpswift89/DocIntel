# CargaMesh Courier CRM: work log

A step-by-step record of how the CRM was built and why. Newest entries at the bottom. **Agents (Claude, Gemini,
Antigravity, Codex…): append an entry for every meaningful change.** Say what changed, why, how it was verified,
and what is still open. Keep entries short; link to code instead of pasting it.

---

## 2026-12-18 · Step 0: decisions (with the product owner)

- **Architecture:** a native macOS app plus **one shared CRM server**. The server is the existing CargaMesh `crm-api`,
  grown into the full courier CRM. Miami and RD staff work on the same data, and the CargaMesh agents keep writing
  to it through the unchanged agent API.
- **App stack:** SwiftUI (Swift 6, macOS 15+), built with XcodeGen + Xcode. Shared models and the API client
  live in the Swift package `CRMKit`.
- **DGII:** **direct e-CF integration** (no PSFE vendor): XML, XMLDSig, seed/token, reception, RFCE, status polling,
  plus a built-in DGII simulator until the courier is certified.
- e-invoicing has been mandatory for small and micro taxpayers since 15 Nov 2026, so B-series NCFs are not
  implemented as fiscal documents.

## Step 1: research (DGII)

Read the official XSDs and extracted the official PDFs (format, signing, web-services description, NG 07-2018,
606/607/608 instructivos). The confirmed facts, with sources and open questions, are in
[`docs/dgii/ECF_SPEC_NOTES.md`](../dgii/ECF_SPEC_NOTES.md). **Read that file before changing anything fiscal.**

## Step 2: data model

- Extended `clients` (now the full customer profile) and `packages` (guía/HAWB, supplier, pieces, volumetric weight,
  location, branch, manifest, customs ref, delivery) in `services/crm-api/src/crm_api/db.py`. The agents' columns
  are untouched.
- New tables in `crm_api/models.py`: users, user_sessions, branches, suppliers, tracking_events, manifests,
  company_profiles, ncf_ranges, fx_rates, fiscal_documents, fiscal_lines, payments, expenses, voided_ncfs.
- Money is `NUMERIC(16,2)` handled as `Decimal`. JSON carries money as 2-decimal strings.
- `PackageStatus` (libs/common) gained the DR lifecycle: manifested → in_transit → arrived_dr → in_customs →
  customs_released → at_branch → out_for_delivery → delivered (and returned).

## Step 3: auth and roles

`crm_api/deps.py`: scrypt password hashes; opaque `cms_…` session tokens, stored only as SHA-256 (revocable,
12 h); lockout after 5 failures for 15 min; 8 roles mapped to permissions. Users are pinned to their tenant, so a
different `X-Tenant-ID` gets 403. The agents' service key keeps full access. On the agent API, staff can read, but
writing needs `packages.write`.

## Step 4: DGII e-CF core (`crm_api/dgii/`)

- `ecf_xml.py` builds E31/E32/E34 in XSD order, RFCE, ANECF and the QR (timbre) URLs, and validates first
  (refusing what DGII would reject).
- `signing.py` signs XMLDSig exactly per "Firmado de e-CF". **Gotcha found:** lxml's subtree C14N emitted a
  spurious `xmlns=""`, which broke the signature for any other verifier. Fixed by re-rooting SignedInfo before
  canonicalizing. Every signature is now verified in tests by **signxml**, an independent implementation.
- `gateway.py` has two implementations. `HttpDgiiGateway` covers the real seed/token/reception/RFCE/status/ANECF
  services. `DgiiSimulator` applies DGII's checks (signature, structure, e-NCF reuse, arithmetic, the RD$250k RFCE
  rule) with DGII's response shapes. The HTTP gateway is tested end to end against the simulator over real sockets.

## Step 5: business services

- `lifecycle.py` is the status graph: every change goes through `transition()` and writes a customer-visible
  tracking event (es-DO text).
- `fiscal.py` covers drafts from packages' charge sheets (USD→DOP at the day's rate), e-NCF allocation from
  authorized ranges (row-locked, expiry-checked), signing, RFCE vs reception routing, status polling, contingency
  (signed but unsent → retried), credit notes (E34) and voiding (→ 608).
- `accounting.py` covers the 606/607/608 TXT (NG 07-2018 layout), the consumer-invoice summary for the OFV, the IT-1
  ITBIS worksheet, sales book, revenue by charge type, collections and AR aging.
- `printing.py` produces the invoice's printed copy (QR v8, security code, signature date) and the 4×6 warehouse
  label (Code128).

## Step 6: API

The CRM API is under `/v1/crm/*` (customers, packages, manifests, invoices, payments, suppliers, expenses,
reports, settings, users, branches, dashboard), plus `/v1/auth/*`, `/v1/ai/*` (the CargaMesh proxy, which carries
the user's identity into approvals) and `/v1/public/track`. The agent API (`/v1/clients`, `/v1/packages`, …) is
unchanged except that:
- agent-registered packages get a guía and tracking events;
- agents can no longer set DR statuses (that bypassed manifests);
- charge sheets no longer carry a fake "B02…" NCF.

## Step 7: migrations, CLI, demo

Alembic migrations ship in the package (`crm_api/migrations`). The server migrates on start (`CRM_AUTO_MIGRATE`),
and the tests run through the migrations. `crm-admin migrate | create-admin | demo`. The demo drives the real API
to produce a realistic month (2 s).

**Verified:** 112 tests pass (3 XSD tests skip until `scripts/fetch_dgii_xsd.sh` is run). That includes 7 CRM
end-to-end tests: intake → manifest → customs → invoice → DGII → payment → delivery, credit note + 607/606/608,
contingency + void, no-range safety, the real-env certificate guard, roles/lockout/tenant isolation, and agent API
coexistence.

**Open:** official-XSD validation (needs the download); Postgres not exercised locally; real DGII TesteCF not
called (needs a real certificate and RNC).

## Step 8: macOS app (`apps/macos`)

- **CRMKit** (SwiftPM) contains:
  - Codable models mirroring `schemas.py`
  - `CRMClient`, with an async URLSession behind a swappable `HTTPTransport`, FastAPI error mapping and every
    CRM endpoint
  - `TokenStore`, which keeps the session token in the Keychain
  - `Fmt`, es-DO money and date formatting with `Decimal`
  - Spanish vocabularies (statuses, DGII code tables)
- **Gotcha:** `JSONEncoder.convertToSnakeCase` turns `includeEcfIn607` into `include_ecf_in607`.
  `CompanyBody` uses explicit keys, and a unit test covers it.
- **App** (SwiftUI, Swift 6, default MainActor isolation, sandboxed): Login, Inicio (KPIs + 14-day intake chart),
  Recepción Miami, Paquetes (timeline, charges, status/hold/deliver, label), Manifiestos, Clientes (profile,
  statement, editor), Facturación e-CF (issue, PDF/print, XML, payment, credit note, void, DGII polling), Gastos
  y suplidores, Contabilidad DGII (606/607/608 preview + TXT export, IT-1, aging), CargaMesh IA (runs,
  approvals), Configuración (company/DGII, certificate, e-NCF ranges, FX, users, password). The sidebar shows
  only what the role allows.
- **Verified:**
  - `swift test`: 5 unit tests.
  - **Live test** against a real server with demo data: signs in, decodes every endpoint the app uses, and runs
    customer → receive → charge → e-CF (accepted) → payment → note.
  - Debug and Release `xcodebuild` succeed with no warnings in app code.
  - The Release app launches sandboxed, stays up and quits cleanly.
  - **Not verified:** the UI by eye. No screenshots were taken in this session, so a human should click through
    each screen once.

## Step 9: fixes found while wiring the app, plus docs for other agents

- Package notes had borrowed the hold schema (required `reason`). They now use `NoteIn {body}`.
- Suppliers can be created by accounting (`expenses.write`) or Miami (`packages.write`).
- The session TTL now reads `CRM_SESSION_HOURS`.
- The `/v1/ai/*` proxy uses the platform's service auth (`outbound_auth_headers`: static token locally, Google
  ID token on Cloud Run) instead of an invented header.
- `CRM_DATA_KEY` accepts any long secret, because Terraform generates 48-char passwords and Fernet needs a
  base64 key. A test covers this.
- The migration revision was renamed to `0001` so `crm-admin migrate --stamp-legacy` works.
- Terraform:
  - `CRM_DATA_KEY` secret and `ORCHESTRATOR_URL` (deterministic Cloud Run URL, which avoids a cycle)
  - `CRM_AUTO_MIGRATE=false`
  - `crm_public` (default true) so the app can reach the CRM
  - crm-api added as an orchestrator invoker
  - **Not validated:** `terraform` isn't installed on this machine.
- Docs:
  - `AGENTS.md` (canonical), `GEMINI.md` (imports it), `CLAUDE.md`, `.agent/rules` and `.agent/workflows`
    (Antigravity)
  - `docs/crm/ARCHITECTURE.md`, `DATA_MODEL.md`, `API.md` (endpoint table generated from OpenAPI, with a test
    that fails when it's stale), `RUNBOOK.md`, `DEVELOPMENT.md`
- Make targets `crm`, `crm-migrate`, `crm-demo`, `crm-admin`, `dgii-xsd` and `macos-*`; script
  `scripts/macos_live_test.sh`.

**Open, for whoever picks this up next (in priority order):**
1. e-CF **receiver** services (ECF_SPEC_NOTES §8 [GAP]). DGII certification needs them.
2. Run `make dgii-xsd` and fix anything the official XSDs reject.
3. Exercise Postgres (docker compose / Cloud SQL) and `terraform validate`.
4. Run DGII TesteCF with a real certificate, RNC and authorized ranges.
5. Have an accountant review the open fiscal questions (607 with e-CF, duties as exempt vs. non-billable).
6. Mac app: notarized distribution, and a human pass over every screen.
7. Customer notifications (WhatsApp/email) when the status changes. Tracking events already carry the texts.

## 2026-12-18 · Step 10: app icon + install

- `apps/macos/scripts/make_icon.swift` draws the icon in CoreGraphics:
  - a dashed route from Miami with a plane, heading to a taped shipping box with a label;
  - sky→Caribbean gradient on the macOS 824-pt rounded square, with a shadow;
  - no SF Symbols, whose license excludes app icons.
- It writes all 10 sizes plus `Contents.json` into `CargaMeshCRM/Assets.xcassets/AppIcon.appiconset`
  (`make macos-icon`). `project.yml` sets `ASSETCATALOG_COMPILER_APPICON_NAME: AppIcon`.
- `make macos-install` builds Release and copies it to `/Applications/CargaMesh CRM.app`, so it opens from
  Spotlight, Launchpad or the Dock.
- **Verified:**
  - rendered PNGs inspected at 1024 and 32 px;
  - the installed bundle has `AppIcon.icns`, `Assets.car` and `CFBundleIconName = AppIcon`;
  - the app is registered with Launch Services.
- The app still needs the CRM server running (`make crm`).

## 2026-12-18 · Step 11: one-click local mode (no login, no terminal)

- **Server:** `GET/POST /v1/auth/local-session` lets the app sign in as the courier's admin with no password.
  - Guards: `APP_ENV=local` + `CRM_LOCAL_AUTOLOGIN` (default true) + a loopback caller. Otherwise it returns 404.
  - The default courier follows the seed order, so Ruta Azul comes first.
  - A local SQLite database from before migrations is renamed to `crm.db.pre-migrations-<ts>.bak` and recreated;
    Postgres and non-local databases are never touched.
  - Tests are in `tests/test_local_mode.py`.
- **App:**
  - `LocalStack` starts `scripts/dev.py --no-web` (CRM + MCP servers + orchestrator) as a child process. It runs
    `uv sync` first on a fresh checkout and stops the stack when the app quits.
  - New `WelcomeView`: a status line, a courier picker, the big "Iniciar CRM local y entrar" button, an
    auto-start checkbox (turned on after the first success), and a link to the real login for company servers.
  - The sidebar shows "Modo local (demo)" and "Cambiar courier".
  - The dev build is no longer sandboxed, because it has to launch processes. `make macos-dist` produces the
    sandboxed staff build without a repo path.
  - Logging uses `os.Logger` (subsystem `do.cargamesh.crm`).
- **Verified:**
  - 119 pytest tests; CRMKit unit tests plus the live test, which now covers local-session.
  - With auto-start on, launching the app started all 5 services, moved the old database aside and signed in
    with no password (audit `auth.local_login`).
  - Quitting the app stopped every service and freed all ports.
  - With clean preferences, the installed app waits for the button and starts nothing.
  - The button calls the same `startLocalAndEnter()` as auto-start, but nobody has clicked it on screen yet.
- **Gotcha:** `defaults write do.cargamesh.crm …` edits the old sandbox container's plist if one exists. The
  unsandboxed app reads `~/Library/Preferences/do.cargamesh.crm.plist`, so use the full path.

## 2026-12-18 · Step 12: CargaMesh IA screen redesign (approval detail)

**Why:** the user found the AI screen weak. Clicking a pending approval should show everything about that package.

**What changed:**
- **CRMKit models.** `AIApproval`, `AIRun` and `AIRunDetail` are now typed; they used to be loose JSON.
  - `AIProposal`, `AIRunState`, `AIItem`, `AIInvoice`, `AIDuties`, `AIBilling` and `AIStep` mirror
    `orchestrator/agents/review.py` (the proposal) and `/v1/runs/{id}` (`run_summary` + state + steps).
  - `AIVocabulary` holds the Spanish labels for review reasons, run statuses, restrictions and value sources.
- **New client calls.** `aiRun(_:)` and `aiDemoBatch(limit:)` were added; `aiDecide` now sends a comment and an
  optional customs-value override.
- **`CargaMeshView.swift`, rewritten:**
  - A header with run metrics.
  - Three tabs: *Por aprobar*, *Corridas* (filterable by status) and *Decididas*.
  - The list refreshes itself every 15 s.
- **Approval detail.** In order, it shows:
  - the decision panel: optional value override with one-click "declarado" / "factura" buttons, a comment that
    is required to reject, a confirm-before-reject dialog, and ⌘↩ to approve;
  - why it needs review: the agents' notes and summary;
  - declared vs invoice vs proposed customs value, and the % difference;
  - the customer, with a link to their record;
  - the package in the CRM, with links to open it and print its label;
  - the items with HS code, duty rate, restriction and confidence;
  - the store invoice, including its raw text;
  - estimated duties and the proposed charge;
  - every agent step, with its tool and model calls;
  - the Miami scan and pre-alert.
  After a decision the screen moves straight to the next pending case.
- **Run detail.** It shows holds, errors, the human decision, the result and the steps.
- **Demo batch.** Added `POST /v1/ai/batches/demo`. It is local-only (404 unless `APP_ENV=local`), needs `ai.use`
  and is audited. It backs the "Procesar lote de prueba" button, which appears only in local mode, so a fresh
  install has cases to review.

**Verified:**
- `AIDecodingTests` decodes real orchestrator output: `Fixtures/ai_samples.json` was captured from eval cases
  GC43 and GC35. If the proposal or run shape changes, regenerate it.
- `test_demo_batch_is_local_only_and_proxied` passes.
- 120 pytest tests pass, ruff is clean and the API doc is in sync.
- CRMKit: 7 unit tests pass, and `make macos-live-test` passes.
- The Release build succeeds and is installed.

**Not verified:** nobody has looked at the screen. The user's running app (started before this change) is still
on the old server code, so the demo-batch button returns 404 until that app is quit and reopened.

## 2026-12-22 · Step 13: production readiness

**What changed:**
- **e-CF receiver** (`receiver.py`, `routers/received.py`, `dgii/b2b_xml.py`, `trust.py`, migration `0002`, Mac screen
  *e-CF recibidos*). Suppliers deliver e-CF; staff approve (signed ACECF + 606 expense) or reject.
- **Bug: RFCE.** DGII's schema requires `<Comprador>` even for an anonymous consumer. It was missing, so every such
  invoice under RD$250,000 would have been rejected. The simulator now applies the schemas too, so it cannot recur.
- **Bug: numbering race.** Two packages arriving at once on a new series (first day, every January 1st) could fail.
  Six copies of the read-then-insert code became `db.next_sequence()`.
- **Bug: shutdown.** A cancelled tool call could keep the orchestrator from ever stopping (`MemoryEventBus.stop`).
- **Sign-in for the orchestrator and dashboard** with CRM accounts. Every route identifies its caller, users are
  pinned to their tenant, and the approver is the signed-in user, not a form field.
- **`APP_ENV=server`**, `docker-compose.prod.yml` and Caddy: a customer installation that starts empty, needs its own
  secrets and exposes only HTTPS. The development compose file now listens on this machine only.
- Dashboard image: the build failed when npm silently skipped a native package. uv is pinned in the Dockerfile.
- Eval fixtures store ages, not dates: GC46 had started failing as the calendar moved. Case ids now come from one
  nonce per pass, so two cases can no longer collide.
- **Bug: contingency.** With DGII down, the customer must be able to pay and take the package, but the server refused
  both until DGII accepted the invoice. Payments and delivery now accept signed and sent invoices
  (`PAYABLE_STATUSES`). An invoice with payments cannot be voided until they are.
- `make macos-live-test` returned an error after passing, because of how it stopped its server.
- **The printed invoice is now an 80 mm ticket** (`printing.py`), the format Dominican courier customers know: guía
  and pounds, the content, then each charge with its ITBIS and value, `E` for exempt lines. The DGII block (QR v8,
  security code, signature date) and the taxed/exempt amounts are kept. Tests: `test_invoice_ticket.py`.

**Verified:** 167 tests on SQLite; 158 on Postgres 17, none skipped (before the contingency fix and the ticket
added nine); both compose stacks on Linux arm64,
including 250 demo packages through the signed-in dashboard; `terraform validate`; Release build of the Mac app;
`make macos-live-test`.

**Not verified:** the ticket on a real thermal printer; DGII's real services (needs a certificate and RNC); the vendored schemas against DGII's current
files; a GCP deployment; the new Mac screen has not been looked at by a person.
