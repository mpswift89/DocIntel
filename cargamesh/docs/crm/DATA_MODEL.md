# Data model (CRM database)

Models live in `services/crm-api/src/crm_api/db.py` (the original agent tables, extended) and `crm_api/models.py`
(CRM tables). Migrations are in `crm_api/migrations/versions/`. Every row carries `tenant_id`. Money columns are
`NUMERIC(16,2)` (`Decimal`).

| Table | Purpose | Key columns / notes |
|---|---|---|
| `tenants`, `rate_cards` | One courier each; pricing (freight/lb, fuel %, handling, insurance, volumetric divisor, FX fallback) | synced from `data/seed/tenants.json` + `data/tenants/*/tenant.json` on start |
| `clients` | **Customers** | `casillero` (unique per tenant, `PREFIX-NNNNN`), `customer_type` individual/company, `first_name`/`last_name`, `doc_type` cedula/rnc/passport + `doc_number`, `fiscal_name`, `wants_fiscal_credit` (→ E31), contact (`email`, `mobile`, `whatsapp`, `phone`), address (`address_line`, `sector`, `city`, `province`, `address_reference`), `branch_id`, `delivery_mode` pickup/home, `credit_limit_dop`, `payment_terms_days`, `status`, `preferred_language`, `marketing_opt_in`, `notes` |
| `packages` | **Packages** | `tracking` (carrier), `hawb` (our guía), `carrier`, `client_id`, `casillero`, `status`, `hold_reason`, `supplier_id`/`merchant`, `description`, `purchase_date`, `pieces`, `weight_lb`, dims, `volumetric_lb`, `billable_lb`, `declared_value_usd`, `invoice_value_usd`, `customs_value_usd`, `duties_usd` + `duties_detail`, `categories`, `billing_invoice_id` (charge sheet), `fiscal_document_id` (e-CF), `warehouse_location`, `branch_id`, `manifest_id`, `customs_ref`, `received_at`, `delivered_at`, `delivered_to`, `source` manual/agent |
| `tracking_events` | Timeline per package | `status`, `location`, `description` (es-DO), `actor`, `public` (shown on the tracking page), `ts` |
| `package_notes` | Free-text notes | `author`, `body` |
| `prealerts` | Customer pre-alerts (agents match scans against them) | |
| `manifests` | Air/ocean consolidations | `number` `PREFIX-MYY-NNNN`, `mawb`, `carrier`, `flight_number`, `origin`, `destination`, `status` open→closed→departed→arrived→in_customs→released→distributed, `departure_at`, `arrival_at` |
| `branches` | Miami warehouse + RD branches | `code`, `kind` warehouse_mia/branch |
| `suppliers` | US stores (merchants) and DR vendors | `kind` merchant/vendor/airline/broker, `rnc` (needed for the 606), `default_expense_type` |
| `billing_invoices` | **Charge sheets** (USD, non-fiscal), one per package | `lines` (JSON quote), `total_usd`, `total_dop`, `fx_dop_per_usd`, `ncf` = `""` |
| `company_profiles` | Issuer data per tenant | `rnc`, `legal_name`, `trade_name`, address + DGII municipio/provincia codes, `dgii_environment` simulator/testecf/certecf/ecf, `cert_p12_enc` + `cert_password_enc` (Fernet, `CRM_DATA_KEY`), `cert_subject`, `cert_expires_at`, `include_ecf_in_607`, `duties_billing_indicator`, `auto_issue_on_billing`, `invoice_footer` |
| `ncf_ranges` | DGII-authorized e-NCF ranges | `ecf_type`, `seq_from`, `seq_to`, `next_seq` (row-locked on allocation), `expires_on` (→ `FechaVencimientoSecuencia`), `active`, `authorization_ref` |
| `fx_rates` | USD→DOP per day | `day`, `usd_dop`, `source` |
| `fiscal_documents` | **e-CF** (E31/E32/E34) | `number` (internal), `ecf_type`, `encf`, buyer snapshot, `issue_date`, `due_date`, `payment_type`, totals (`taxed_dop`, `exempt_dop`, `non_billable_dop`, `itbis_dop`, `total_dop`, `total_usd`, `fx_usd_dop`), `paid_dop`, `credited_dop`, `status` draft/signed/sent/accepted/accepted_conditional/rejected/voided, `dgii_route` ecf/rfce, `dgii_environment`, `track_id`, `dgii_code`, `dgii_messages`, `sequence_consumed`, `security_code`, `signed_at`, `signed_xml`, `rfce_xml`, `qr_url`, `ref_*` (E34 → original) |
| `fiscal_lines` | Invoice lines | `kind` freight/fuel/handling/insurance/duties/other, `billing_indicator` (1 ITBIS 18%, 4 exempt, 0 non-billable), `is_service`, `quantity`, `unit_price_dop`, `amount_dop`, `itbis_dop`, `amount_usd`, `package_id` |
| `payments` | Collections | `document_id`, `method` (→ 607 payment columns), `amount_dop`, `paid_on`, `reference`, `voided` |
| `expenses` | Purchases → **606** | supplier, `ncf`, `ncf_modified`, `issued_on`, `paid_on`, `expense_type` (01–11), `services_dop`, `goods_dop`, ITBIS (facturado, retenido, proporcionalidad, al costo), ISR type + amount, ISC, other taxes, tip, `payment_form` (01–07) |
| `received_ecf` | e-CF that suppliers deliver to us | `issuer_rnc`, `encf` (unique per tenant and issuer), amounts, `status` received/approved/rejected, `xml`, `arecf_xml`, `acecf_xml`, `sent_to_*`, `delivery_error`, `expense_id` (→ `expenses`), `trust_note` |
| `commercial_approvals` | Customers' ACECF about invoices we issued | `document_id`, `approved`, `reason`, `xml` |
| `voided_ncfs` | **608** | `encf`, `voided_on`, `void_type` (01–10), `reason` |
| `users`, `user_sessions` | Staff accounts and sessions | `role`, `password_hash` (scrypt), `failed_logins`, `locked_until`; sessions store only `sha256(token)` |
| `sequences` | Per-tenant counters (casilleros, guías, invoice and manifest numbers) | always through `db.next_sequence()`, which is atomic |
| `idempotency_keys` | Agent API idempotency | |
| `audit_log` | Who did what | `actor` (`user:<email>` or `service:…`), `action`, `entity`, `entity_id`, `detail` |
