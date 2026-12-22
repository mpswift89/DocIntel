# Optional Postgres for the demo crm-api and the orchestrator run store (RUN_STORE_URL).
# Connections use the Cloud SQL Unix socket mounted at /cloudsql by Cloud Run.

resource "random_password" "db" {
  length  = 32
  special = false
}

resource "google_sql_database_instance" "this" {
  project             = var.project_id
  name                = var.name
  region              = var.region
  database_version    = "POSTGRES_17"
  deletion_protection = var.deletion_protection

  settings {
    tier              = var.tier
    edition           = "ENTERPRISE"
    availability_type = var.high_availability ? "REGIONAL" : "ZONAL"
    user_labels       = var.labels

    backup_configuration {
      enabled                        = true
      point_in_time_recovery_enabled = true
    }

    ip_configuration {
      ipv4_enabled = true # no authorized networks: reachable only via the Cloud SQL connector / socket
      ssl_mode     = "ENCRYPTED_ONLY"
    }
  }
}

resource "google_sql_database" "db" {
  for_each = toset(var.databases)
  project  = var.project_id
  instance = google_sql_database_instance.this.name
  name     = each.value
}

resource "google_sql_user" "app" {
  project  = var.project_id
  instance = google_sql_database_instance.this.name
  name     = "cargamesh"
  password = random_password.db.result
}

# One connection-string secret per database, e.g. CRM_DATABASE_URL / RUN_STORE_URL
resource "google_secret_manager_secret" "url" {
  for_each  = var.url_secrets
  project   = var.project_id
  secret_id = each.key
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "url" {
  for_each    = var.url_secrets
  secret      = google_secret_manager_secret.url[each.key].id
  secret_data = "postgresql+psycopg://cargamesh:${random_password.db.result}@/${each.value.database}?host=/cloudsql/${google_sql_database_instance.this.connection_name}"
}

resource "google_secret_manager_secret_iam_member" "url_readers" {
  for_each  = { for pair in flatten([for s, cfg in var.url_secrets : [for m in cfg.readers : { s = s, m = m }]]) : "${pair.s}|${pair.m}" => pair }
  project   = var.project_id
  secret_id = google_secret_manager_secret.url[each.value.s].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = each.value.m
}
