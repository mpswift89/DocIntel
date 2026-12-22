# Development guide

## Set up

```bash
make setup                 # Python 3.13 workspace (uv), dashboard deps, seed data
make crm                   # http://127.0.0.1:8100/docs. First start: migrations + demo data (APP_ENV=local)
make crm-demo              # optional: a day of activity through the real API
make macos-install         # put the app in /Applications, open it and click "Iniciar CRM local y entrar":
                           # it starts the local stack itself and signs in without a password (see AGENTS.md)
make dev                   # optional: everything incl. orchestrator → the CargaMesh screen comes alive
```
Requirements: uv, Python 3.13, Node 22 (dashboard), Xcode 16+ (macOS 15 SDK) and `brew install xcodegen` for the
app. Start over with `make reset`, which deletes `data/runtime`, including the local `crm-data.key`.

## Layout (CRM server)

```
services/crm-api/src/crm_api/
  main.py          app factory, agent API, router mounting
  deps.py          auth (sessions, service key), roles → permissions, tenant pinning
  models.py        CRM tables          db.py   agent tables + audit helper
  schemas.py       JSON serializers + input models
  lifecycle.py     package status graph + tracking events
  fiscal.py        e-CF: drafts, e-NCF allocation, issue/submit/refresh, credit notes, voids
  accounting.py    606/607/608 TXT, IT-1 worksheet, aging, sales book
  printing.py      invoice PDF (QR), 4×6 label
  dgii/            ecf_xml (build/validate), signing (XMLDSig), gateway (HTTP + simulator)
  routers/         admin, customers, packages (+ manifests), billing, ai (+ dashboard, public tracking)
  migrations/      Alembic          migrate.py   upgrade/revision helpers          cli.py   crm-admin
  seed.py          tenants sync + local demo data
```

## Changing the schema

1. Edit `models.py` or `db.py`.
2. Generate a migration against a database at the current head:
   ```bash
   uv run python -c "from crm_api.db import make_engine; from crm_api.migrate import upgrade, revision; \
     e = make_engine('sqlite:////tmp/mig.db'); upgrade(e); revision(e, 'describe the change')"
   ```
3. Rename the file to `NNNN_<slug>.py`, set `revision`/`down_revision` to match, and **read it**. Autogenerate
   misses renames and server defaults. SQLite uses batch mode, which is automatic.
4. `make test` (the tests build every database through the migrations), then update `DATA_MODEL.md`.

## Adding an endpoint

Put it in the router for its area. Declare the permission with `Annotated[Principal, Depends(require("…"))]`,
filter by `t.id`, call `record_audit` for writes, and serialize with `schemas.py`. Then:
- add a test in `services/crm-api/tests/`;
- run `uv run python scripts/gen_api_doc.py`;
- if the app uses it, add the method to `CRMKit/APIClient.swift` and a model in `Models.swift`, extend
  `LiveServerTests.swift`, and run `make macos-live-test`.

## Mac app

- `apps/macos/project.yml` is the XcodeGen spec (`make macos-project`). Open `CargaMeshCRM.xcodeproj` in Xcode for
  previews and debugging.
- `CRMKit` holds models, the API client, Keychain and formatting. It has no UI and is unit-tested with Swift Testing.
- `CargaMeshCRM/AppState.swift` holds the session, navigation, permissions, and `run {}` for every API call.
- One file per screen in `CargaMeshCRM/Views/`. Labels are Spanish. Money is shown with `Fmt.dop`, which takes
  `Decimal` and never `Double`.

## Testing

| Command | What |
|---|---|
| `make test` | All Python tests (agents, MCP, CRM flow, DGII XML/signing/simulator/HTTP gateway) |
| `CRM_TEST_POSTGRES_URL=postgresql+psycopg://… make test` | The same tests on Postgres, one throwaway database per test |
| `make dgii-xsd-check DIR=…` | Compares the vendored DGII schemas with files you downloaded in a browser |
| `make macos-test` | CRMKit unit tests |
| `make macos-live-test` | CRMKit vs. a throwaway server: decodes every endpoint, runs a full write flow |
| `make evals` | Agent golden set |
