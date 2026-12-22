# One least-privilege service account per workload. Cross-service invoker grants live with the
# Cloud Run services (module cloud_run_service, invoker_members); project-level roles live here.

locals {
  accounts = {
    orchestrator  = "Orchestrator: agents, HITL, model routing"
    mcp-crm-read  = "MCP server: CRM reads"
    mcp-crm-write = "MCP server: guarded CRM writes"
    mcp-tariff-kb = "MCP server: tariff knowledge base (hybrid RAG)"
    crm-api       = "Courier CRM API (demo CRM)"
    dashboard     = "Ops dashboard (static + API proxy)"
    pubsub-push   = "Identity Pub/Sub uses to push to the orchestrator"
  }

  project_roles = {
    orchestrator  = ["roles/aiplatform.user", "roles/logging.logWriter", "roles/cloudtrace.agent", "roles/cloudsql.client"]
    mcp-tariff-kb = ["roles/aiplatform.user", "roles/bigquery.jobUser", "roles/logging.logWriter"]
    mcp-crm-read  = ["roles/logging.logWriter"]
    mcp-crm-write = ["roles/logging.logWriter"]
    crm-api       = ["roles/logging.logWriter", "roles/cloudsql.client"]
    dashboard     = ["roles/logging.logWriter"]
    pubsub-push   = []
  }

  bindings = flatten([for sa, roles in local.project_roles : [for r in roles : { sa = sa, role = r }]])
}

resource "google_service_account" "this" {
  for_each     = local.accounts
  project      = var.project_id
  account_id   = substr("${var.prefix}-${each.key}", 0, 30)
  display_name = each.value
}

resource "google_project_iam_member" "roles" {
  for_each = { for b in local.bindings : "${b.sa}|${b.role}" => b }
  project  = var.project_id
  role     = each.value.role
  member   = "serviceAccount:${google_service_account.this[each.value.sa].email}"
}
