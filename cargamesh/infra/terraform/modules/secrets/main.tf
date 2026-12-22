# Secret Manager secrets the services resolve through GcpSecretManagerProvider (by these exact names).
# Generated values land in Terraform state: use a remote, access-controlled backend (envs/dev/versions.tf),
# or set manage_values = false and add versions out of band.

resource "random_password" "generated" {
  for_each = var.manage_values ? toset(keys(var.secrets)) : toset([])
  length   = 48
  special  = false
}

resource "google_secret_manager_secret" "this" {
  for_each  = var.secrets
  project   = var.project_id
  secret_id = each.key
  labels    = var.labels

  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "this" {
  for_each    = var.manage_values ? var.secrets : {}
  secret      = google_secret_manager_secret.this[each.key].id
  secret_data = random_password.generated[each.key].result
}

resource "google_secret_manager_secret_iam_member" "accessors" {
  for_each  = { for pair in flatten([for s, members in var.secrets : [for m in members : { s = s, m = m }]]) : "${pair.s}|${pair.m}" => pair }
  project   = var.project_id
  secret_id = google_secret_manager_secret.this[each.value.s].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = each.value.m
}
