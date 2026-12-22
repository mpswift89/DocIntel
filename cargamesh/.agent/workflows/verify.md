---
description: Verify a change to CargaMesh end to end before handing it back
---

1. Run `make lint` and fix anything it reports.
2. Run `make test`. All tests must pass.
3. If anything under `apps/macos` changed, run `make macos-test` and `make macos-build`.
4. If an API response shape changed, run `make macos-live-test`.
5. If the agent pipeline changed, run `make evals` and compare with `evals/reports/latest.md`.
6. Append an entry to `docs/crm/WORKLOG.md` (what, why, how verified, open items).
