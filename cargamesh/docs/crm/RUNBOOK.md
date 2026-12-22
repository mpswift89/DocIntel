# Runbook: operating the courier CRM

## Configuration

| Variable | Where | Meaning |
|---|---|---|
| `APP_ENV` | env | `local` (SQLite, demo seed, auto keys), `server` (own server, no demo data, own secrets required) or `gcp` |
| `CRM_DATABASE_URL` | secret | `postgresql+psycopg://…` in production; SQLite file under `data/runtime/` locally |
| `CRM_API_KEY` | secret | Service key for the agents and MCP servers (`Authorization: Bearer …`) |
| `CRM_DATA_KEY` | secret | Encrypts the company's .p12 and its password at rest. **Back it up: losing it means re-uploading the certificate.** |
| `SERVICE_TOKEN` | secret | CRM → orchestrator and orchestrator → MCP servers |
| `CRM_PUBLIC_URL` | env | Public `https://` address, used to show the receiver URL to register at DGII |
| `DGII_TRUSTED_CA_FILE` | env | PEM bundle from `make indotel-cas`; required to receive e-CF in production |
| `ORCHESTRATOR_URL` | env | Where `/v1/ai/*` forwards to |
| `CRM_AUTO_MIGRATE` | env | `true` locally. `false` in production, where `crm-admin migrate` runs as a release step. |
| `CRM_SESSION_HOURS` | env | Staff session lifetime (default 12) |
| `DGII_SIMULATOR_PROCESSING_S` | env | Simulator only: answer "En Proceso" for N seconds (to exercise polling) |
| `CRM_LOCAL_AUTOLOGIN` | env | Local only (default true): lets the Mac app on the same machine sign in without a password. Has no effect unless `APP_ENV=local`. |
| `CRM_DEMO_PASSWORD` | env | Local only: overrides the demo password from `data/seed/crm_demo.json` |

## Deploying on one server (the simplest customer installation)

You need a Linux server with Docker, two DNS names pointing to it, and ports 80 and 443 open.

1. `cp .env.prod.example .env.prod` and fill in every value. Store a copy of `CRM_DATA_KEY` somewhere else.
2. Describe the courier in `data/tenants/<id>/tenant.json` (rates, prefix). The Backstage template shows the format.
3. `make prod-check`, then `make prod-up`. Caddy obtains the HTTPS certificates by itself.
4. Create the first admin:
   `docker compose -f docker-compose.prod.yml --env-file .env.prod exec crm-api crm-admin create-admin --tenant <id> --email … --name …`
5. Continue with "In the app" below.

- **Backup (daily, from cron):** `docker compose -f docker-compose.prod.yml --env-file .env.prod exec -T postgres pg_dump -U cargamesh -Fc cargamesh > cargamesh-$(date +%F).dump`, then copy the file to another machine.
- **Restore:** `… exec -T postgres pg_restore -U cargamesh -d cargamesh --clean --if-exists < file.dump`.
- **Update:** back up, `git pull`, `make prod-up`. Migrations run when `crm-api` starts.

## Deploying (GCP)

1. `make tf-plan TF_ENV=dev`, then apply. This creates Cloud Run services, Cloud SQL, Secret Manager entries
   (including `CRM_DATA_KEY`) and IAM.
2. Build and push images (`cloudbuild.yaml`).
3. **Migrate before shifting traffic:** run `crm-admin migrate` as a Cloud Run job with the same image and
   secrets.
4. Deploy `crm-api`. `crm_public = true` makes it reachable by the Mac app; its own auth protects every route
   except `/healthz` and `/v1/public/track`.
5. **First admin per courier:** `crm-admin create-admin --tenant <id> --email … --name …` (prompts for the
   password). The admin then creates the other users in the app under Configuración → Usuarios.
6. **In the app, Configuración → Empresa y DGII:**
   - RNC, legal name, address and municipio/provincia codes, exactly as registered at the DGII
   - e-NCF ranges authorized by the DGII
   - today's USD rate
7. **Distribute the Mac app:** build it with `make macos-dist`. That build is sandboxed, has no local-server
   button and no repo path. Sign it with a Developer ID and notarize it (`notarytool`). Never ship the dev build
   (`make macos-install`): it isn't sandboxed and can start processes from the repo. Users set the server
   URL on the login screen; `https://` is mandatory for anything other than localhost.

## DGII certification (becoming an electronic issuer)

The CRM ships in `simulator` mode. To issue real e-CF, follow DGII's current *proceso de certificación* (check the
official guide; the steps below are the outline):

1. The company obtains a **digital certificate for tax procedures** (persona física representing the company) from
   a DGII-authorized certifying entity, as a `.p12`.
2. Apply in the DGII **Oficina Virtual** to become an electronic issuer, and request e-NCF sequences per type
   (E31, E32, E34, …).
3. In the app: install the `.p12` (Configuración → Certificado), load the authorized ranges, and switch the
   environment to **TesteCF**. Issue the test set DGII requires. `invoices/refresh-pending` polls the results.
4. Switch to **CerteCF** for the certification stage and complete DGII's validations. DGII also asks for
   the company's *receiver* address: the app shows it in **e-CF recibidos**, with anything still missing.
5. Run `make indotel-cas` and set `DGII_TRUSTED_CA_FILE`. After DGII authorizes production, switch to **eCF**. From then on every invoice is legally binding.

A test certificate (`NOT VALID FOR DGII`) is refused outside the simulator. Switching environments never re-sends
old documents: each one keeps the `dgii_environment` it was issued in.

## Daily operations

- **Supplier invoices.** They arrive in **e-CF recibidos**. Approve (creates the 606 expense) or reject with a reason.
  "Aprobado, sin enviar" means DGII or the supplier was unreachable: press **Reenviar**.
- **DGII unreachable.** Invoices stay `signed`; the customer can pay and take the package. The app's "Consultar
  DGII" (or a scheduler calling `POST /v1/crm/invoices/refresh-pending` every 5 min) resubmits them and polls the
  `sent` ones. Watch the dashboard's "e-CF pendientes DGII".
- **Rejected e-CF.** Read `dgii_messages`, fix the data (customer RNC, company data, range), then **void** the
  rejected document (its e-NCF is reported in the 608 when DGII says it was consumed) and invoice the packages
  again.
- **Wrong amount on an accepted e-CF.** Issue a credit note (E34). Accepted documents are never edited or voided.
- **Range running out.** Configuración → Secuencias shows "Disponibles" in red under 100. Request more from DGII
  before it reaches 0; with no range, invoicing fails with `409` and consumes nothing.
- **Month end (by the 15th):** Contabilidad DGII → export 606, 607 and 608 for the previous period and upload them
  in the Oficina Virtual. Use the ITBIS worksheet for the IT-1. **Have the accountant review before filing.**

## Backups and recovery

- Cloud SQL: automated daily backups + PITR (enable `backup_configuration` on the instance; keep ≥ 10 years of
  fiscal records exported, as DR law requires invoices and books to be retained).
- Back up `CRM_DATA_KEY` separately from the database.
- Restore drill: restore to a new instance, point a staging `crm-api` at it, and run `make macos-live-test`
  against staging.

## Rotating CRM_DATA_KEY

The key decrypts `company_profiles.cert_p12_enc` / `cert_password_enc`. To rotate: add the new secret version, then
re-upload each company's certificate from the app (which re-encrypts it with the new key). Alternatively, run a
one-off script that decrypts with the old key and encrypts with the new one. Disable the old version only after
that.

## Security notes

- Passwords: scrypt. Five failures lock the account for 15 min. Sessions are opaque and revocable, stored only as
  hashes, and revoked on password change.
- Every write is in `audit_log` with the user's email.
- The Mac app keeps its session token in the login Keychain and runs sandboxed (network client + user-selected
  files only).
- Public tracking needs both the guía and the casillero, so guías can't be enumerated.
