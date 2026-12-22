# CRM server API

Base URL: `https://<your-crm-host>`, or `http://127.0.0.1:8100` locally. Interactive docs are at `/docs` (Swagger)
and the schema at `/openapi.json`. The endpoint table below is **generated**: run
`uv run python scripts/gen_api_doc.py` after adding or changing a route. A test fails while it is stale.

## Authentication

| Caller | How | Scope |
|---|---|---|
| Staff (macOS app) | `POST /v1/auth/login {email, password, client}` → `{token, expires_in, user, tenant}`. Send `Authorization: Bearer cms_…`. | The user's tenant only. Permissions come from the role. |
| Web dashboard | `POST /v1/session` on the orchestrator with a CRM account. The session is an HttpOnly cookie; writes need the header `X-CargaMesh-Request`. | Like staff: own tenant, role permissions (`ai.use`, `ai.approve`, …). |
| Other electronic issuers | Signed seed → token, on `/ecf/{tenant}/fe/…` (ECF_SPEC_NOTES §9) | Deliver documents to that tenant only. |
| CargaMesh agents, MCP servers | `Authorization: Bearer $CRM_API_KEY` + `X-Tenant-ID: <tenant>` | Every permission, any tenant. |
| Mac app on a dev machine | `POST /v1/auth/local-session {tenant_id?}`, no password. `GET` on the same path says whether it's offered. | **Only** `APP_ENV=local` + `CRM_LOCAL_AUTOLOGIN` + a loopback caller; otherwise 404. Signs in as the courier's admin. |
| Customers (tracking page) | none | `GET /v1/public/track?tenant&code&casillero`: requires the guía (or tracking) **and** the casillero. |

Sessions last `CRM_SESSION_HOURS` (default 12) and are revoked on logout or password change. Five wrong passwords
lock the account for 15 minutes (`423`).

Roles → permissions (`crm_api/deps.py`):

| Role | Typical user | Highlights |
|---|---|---|
| admin | owner | everything, including users |
| manager | branch/ops manager | everything except managing users |
| accounting | contador | invoices (issue/void), payments, expenses, reports, read packages |
| warehouse_mia | Miami warehouse | receive, charge, manifests, labels |
| operations_dr | RD operations | DR statuses, manifests, delivery |
| cashier | branch counter | collect payments, issue invoices, deliver |
| customer_service | call center | read customers/packages, edit customers |
| driver | delivery | read packages, mark delivered |

## Conventions

- JSON in and out. Keys are `snake_case`. **Money** is a string with 2 decimals (`"3684.45"`). Dates are
  `YYYY-MM-DD` and timestamps are ISO-8601 UTC with `Z`.
- Lists answer `{items: [...], total?: n}` and take `limit` / `offset`.
- Errors answer `{detail: "message"}`; FastAPI validation errors answer `422` with `detail` as a list.
  - `401`: no or expired session
  - `403`: missing permission or another tenant
  - `404`: not found in your tenant
  - `409`: the state doesn't allow it (e.g. delivering an unpaid package, voiding an accepted e-CF)
  - `423`: account locked
  - `502` / `503`: CargaMesh or DGII unreachable
- PDFs (`/invoices/{id}/pdf`, `/packages/{id}/label.pdf`), the signed XML, the manifest CSV and the DGII TXT
  (`/reports/60x?format=txt`) are returned as files with a `Content-Disposition` file name. DGII TXT files are
  named `DGII_F_<606|607|608>_<RNC>_<AAAAMM>.TXT`.

## Typical flows

**Miami intake:** `POST /v1/crm/packages/receive` gives a guía (HAWB) and puts the package in `received_mia`, or in
`on_hold` when the casillero isn't identified. Then `POST /packages/{id}/charges {customs_value_usd}` produces the
charge sheet and `ready_for_dispatch`, and `GET /packages/{id}/label.pdf` prints the label. With
`use_cargamesh: true` the scan goes to the agents instead and the answer is `{mode: "cargamesh", run_id}`.

**Flight:** `POST /manifests`, then `POST /manifests/{id}/packages {package_ids}`, then `POST /manifests/{id}/advance`
through `closed → departed → arrived → in_customs → released → distributed`. Each step moves every package and
writes tracking events.

**Invoice (e-CF):** `POST /v1/crm/invoices {customer_id, package_ids}` with `issue_now` true by default. The server:
- picks E31 if the customer asked for crédito fiscal, otherwise E32;
- allocates the e-NCF and signs;
- sends to DGII, through RFCE for E32 under RD$250,000;
- returns the document with `status` `accepted`, `accepted_conditional`, `rejected`, `sent` (still in process:
  poll `/refresh`) or `signed` (DGII unreachable: retried by `/invoices/refresh-pending`).

**Collect and deliver:** `POST /v1/crm/payments`, then `POST /packages/{id}/deliver`. Delivery requires a paid,
accepted invoice unless the customer has credit terms or a user with `invoices.issue` sets `allow_unpaid`.

**Correct:** an accepted e-CF gets `POST /invoices/{id}/credit-note` (E34). A signed-unsent or rejected one gets
`POST /invoices/{id}/void`, which puts it in the 608.

**Month end:** pull the following, and export the TXT files for the DGII Oficina Virtual:
- `GET /v1/crm/reports/607?period=AAAAMM`, plus `606` and `608`
- `/reports/itbis` (IT-1 worksheet)
- `/reports/aging`, `/reports/sales-book`

## Endpoints

<!-- BEGIN ENDPOINTS (generated by scripts/gen_api_doc.py) -->
### admin

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/crm/users` | List Users |
| `POST` | `/v1/crm/users` | Create User |
| `PUT` | `/v1/crm/users/{user_id}` | Update User |
| `GET` | `/v1/crm/branches` | List Branches |
| `POST` | `/v1/crm/branches` | Create Branch |
| `PUT` | `/v1/crm/branches/{branch_id}` | Update Branch |

### auth

| Method | Path | Notes |
|---|---|---|
| `POST` | `/v1/auth/login` | Login |
| `GET` | `/v1/auth/local-session` | Whether this server offers passwordless local sign-in, and for which demo couriers. |
| `POST` | `/v1/auth/local-session` | Sign in as the courier's admin without a password: APP_ENV=local + loopback caller only (404 otherwise). |
| `POST` | `/v1/auth/logout` | Logout |
| `GET` | `/v1/auth/me` | Me |
| `POST` | `/v1/auth/password` | Change Password |

### cargamesh

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/ai/status` | Ai Status |
| `GET` | `/v1/ai/runs` | Ai Runs |
| `GET` | `/v1/ai/runs/{run_id}` | Ai Run |
| `GET` | `/v1/ai/approvals` | Ai Approvals |
| `POST` | `/v1/ai/batches/demo` | Local only: send N synthetic Miami scans through the agents (fills runs and approvals to try the flow). |
| `POST` | `/v1/ai/approvals/{approval_id}/decision` | Ai Decide |

### customers

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/crm/customers` | Search |
| `POST` | `/v1/crm/customers` | Create |
| `GET` | `/v1/crm/customers/{customer_id}` | Get |
| `PUT` | `/v1/crm/customers/{customer_id}` | Update |
| `GET` | `/v1/crm/customers/{customer_id}/statement` | Account statement: invoices, credit notes and payments in date order with a running balance. |

### dashboard

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/crm/dashboard` | Dashboard |

### e-CF receiver (public)

| Method | Path | Notes |
|---|---|---|
| `GET` | `/ecf/{tenant_id}/fe/{service}` | Receiver Get |
| `POST` | `/ecf/{tenant_id}/fe/{service}` | Receiver Post |

### expenses

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/crm/expenses` | List Expenses |
| `POST` | `/v1/crm/expenses` | Create Expense |
| `DELETE` | `/v1/crm/expenses/{expense_id}` | Delete Expense |

### invoices

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/crm/invoices` | List Invoices |
| `POST` | `/v1/crm/invoices` | Create Invoice |
| `GET` | `/v1/crm/invoices/{document_id}` | Get Invoice |
| `POST` | `/v1/crm/invoices/{document_id}/issue` | Issue Invoice |
| `POST` | `/v1/crm/invoices/{document_id}/submit` | Retry sending a signed invoice (DGII was unreachable when it was issued). |
| `POST` | `/v1/crm/invoices/{document_id}/refresh` | Refresh |
| `POST` | `/v1/crm/invoices/refresh-pending` | Poll DGII for every sent invoice and retry signed ones (the app calls this periodically). |
| `POST` | `/v1/crm/invoices/{document_id}/credit-note` | Create Credit Note |
| `POST` | `/v1/crm/invoices/{document_id}/deliver` | Send an accepted e-CF to the customer company's own receiver (address from DGII's directory). |
| `POST` | `/v1/crm/invoices/{document_id}/void` | Void Invoice |
| `GET` | `/v1/crm/invoices/{document_id}/pdf` | Invoice Pdf |
| `GET` | `/v1/crm/invoices/{document_id}/xml` | Invoice Xml |

### packages

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/crm/packages` | List Packages |
| `GET` | `/v1/crm/packages/{package_id}` | Get Package |
| `PATCH` | `/v1/crm/packages/{package_id}` | Update Package |
| `POST` | `/v1/crm/packages/receive` | Receive |
| `POST` | `/v1/crm/packages/{package_id}/charges` | Value the package and produce its charge sheet by hand (the agents do this automatically). |
| `POST` | `/v1/crm/packages/{package_id}/status` | Set Status |
| `POST` | `/v1/crm/packages/bulk-status` | Bulk Status |
| `POST` | `/v1/crm/packages/{package_id}/hold` | Hold |
| `POST` | `/v1/crm/packages/{package_id}/deliver` | Deliver |
| `POST` | `/v1/crm/packages/{package_id}/notes` | Add Note |
| `GET` | `/v1/crm/packages/{package_id}/label.pdf` | Label |
| `GET` | `/v1/crm/manifests` | List Manifests |
| `POST` | `/v1/crm/manifests` | Create Manifest |
| `GET` | `/v1/crm/manifests/{manifest_id}` | Get Manifest Detail |
| `POST` | `/v1/crm/manifests/{manifest_id}/packages` | Add To Manifest |
| `DELETE` | `/v1/crm/manifests/{manifest_id}/packages/{package_id}` | Remove From Manifest |
| `POST` | `/v1/crm/manifests/{manifest_id}/advance` | Advance Manifest |
| `GET` | `/v1/crm/manifests/{manifest_id}/export.csv` | Manifest listing for the airline / customs broker (one row per package). |

### payments

| Method | Path | Notes |
|---|---|---|
| `POST` | `/v1/crm/payments` | Add Payment |
| `GET` | `/v1/crm/payments` | List Payments |
| `POST` | `/v1/crm/payments/{payment_id}/void` | Void Payment |

### public

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/public/track` | Customer-facing tracking. Requires the casillero as a second factor so guías can't be enumerated. |

### received e-CF

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/crm/received-ecf` | List Received |
| `GET` | `/v1/crm/received-ecf/{received_id}` | Get Received |
| `POST` | `/v1/crm/received-ecf/{received_id}/decision` | Commercial approval or rejection: signs the ACECF, sends it, and records approved purchases in the 606. |
| `POST` | `/v1/crm/received-ecf/{received_id}/resend` | Send a decision again when DGII or the supplier could not be reached. |
| `GET` | `/v1/crm/received-ecf-address` | The base URL to register in DGII's directory, and whether this company is ready to receive. |

### reports

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/crm/reports/607` | R607 |
| `GET` | `/v1/crm/reports/606` | R606 |
| `GET` | `/v1/crm/reports/608` | R608 |
| `GET` | `/v1/crm/reports/itbis` | Itbis |
| `GET` | `/v1/crm/reports/sales-book` | Sales Book |
| `GET` | `/v1/crm/reports/aging` | Aging |

### settings

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/crm/settings/company` | Get Company |
| `PUT` | `/v1/crm/settings/company` | Put Company |
| `POST` | `/v1/crm/settings/certificate` | Upload Certificate |
| `GET` | `/v1/crm/settings/ncf-ranges` | List Ranges |
| `POST` | `/v1/crm/settings/ncf-ranges` | Add Range |
| `POST` | `/v1/crm/settings/ncf-ranges/{range_id}/deactivate` | Deactivate Range |
| `GET` | `/v1/crm/settings/fx-rates` | List Fx |
| `PUT` | `/v1/crm/settings/fx-rates` | Set Fx |

### suppliers

| Method | Path | Notes |
|---|---|---|
| `GET` | `/v1/crm/suppliers` | List Suppliers |
| `POST` | `/v1/crm/suppliers` | Create Supplier |
| `PUT` | `/v1/crm/suppliers/{supplier_id}` | Update Supplier |

### agent API

| Method | Path | Notes |
|---|---|---|
| `GET` | `/healthz` | Healthz |
| `GET` | `/v1/tenants` | List Tenants |
| `GET` | `/v1/tenants/{tenant_id}` | Get Tenant |
| `GET` | `/v1/clients` | List Clients |
| `GET` | `/v1/clients/{client_id}` | Get Client |
| `GET` | `/v1/prealerts` | List Prealerts |
| `POST` | `/v1/prealerts` | Create Prealert |
| `GET` | `/v1/packages` | List Packages |
| `POST` | `/v1/packages` | Register Package |
| `GET` | `/v1/packages/by-tracking/{tracking}` | Package By Tracking |
| `GET` | `/v1/packages/{package_id}` | Get Package |
| `POST` | `/v1/packages/{package_id}/hold` | Hold Package |
| `POST` | `/v1/packages/{package_id}/status` | Set Status |
| `POST` | `/v1/packages/{package_id}/valuation` | Apply Valuation |
| `GET` | `/v1/packages/{package_id}/notes` | List Notes |
| `POST` | `/v1/packages/{package_id}/notes` | Add Note |
| `POST` | `/v1/billing-invoices` | Create Billing Invoice |
| `GET` | `/v1/billing-invoices` | List Invoices |
| `GET` | `/v1/rate-card` | Rate Card |
| `GET` | `/v1/stats` | Stats |
| `GET` | `/v1/audit` | Audit Log |
| `POST` | `/v1/admin/reset` | Reset |
| `POST` | `/v1/admin/fixtures` | Load Fixtures |
<!-- END ENDPOINTS -->
