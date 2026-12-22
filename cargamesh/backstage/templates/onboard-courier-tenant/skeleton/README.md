# ${{ values.name }}

CargaMesh tenant `${{ values.tenantId }}` · casilleros `${{ values.casilleroPrefix }}-xxxxx` · ${{ values.city }}

- `tenant.json`: tenant record + rate card, loaded by `cargamesh_common.rules` and upserted by crm-api on start.
- CRM adapter: `${{ values.crmAdapter }}`. For `generic_rest_crm`, add a mapping next to this file and point
  `CRM_MAPPING_FILE` at it (see `data/seed/crm_mappings/example_vendor_crm.yaml`).

Checklist after merge: run `make test evals`, then process a synthetic batch for the tenant from the dashboard.
