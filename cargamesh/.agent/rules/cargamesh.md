---
trigger: always_on
---

# CargaMesh workspace rules (Antigravity)

Follow `AGENTS.md` at the repo root: it is the canonical guide (architecture, commands, invariants, definition of
done). In short:

- Agents/orchestrator use only the Base* adapters, never the CRM database directly.
- Package statuses change only through `crm_api/lifecycle.transition()`.
- Money is `Decimal`, serialized as 2-decimal strings.
- Signed e-CF are immutable: correct them with an E34 credit note, void unsent ones (→ 608).
- Every schema change ships an Alembic migration; every endpoint declares a permission.
- Only fictional data: example.com, 555 phones, RNC starting with 9, "(demo)".
- Before finishing: `make lint test` (plus `make macos-test macos-build` for Swift) and a `docs/crm/WORKLOG.md` entry.
