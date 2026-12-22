# Analytics + retrieval store:
#   run_events : every agent event (via the Pub/Sub BigQuery subscription)
#   tariff_kb  : hybrid-RAG corpus for mcp-tariff-kb (BigQueryVectorStore; VECTOR_SEARCH, COSINE)

resource "google_bigquery_dataset" "this" {
  project                    = var.project_id
  dataset_id                 = var.dataset_id
  location                   = var.location
  description                = "CargaMesh agent events and tariff knowledge base"
  labels                     = var.labels
  delete_contents_on_destroy = var.delete_contents_on_destroy
}

resource "google_bigquery_table" "run_events" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.this.dataset_id
  table_id            = "run_events"
  deletion_protection = var.deletion_protection
  labels              = var.labels

  time_partitioning {
    type  = "DAY"
    field = "publish_time"
  }

  # matches a BigQuery subscription with write_metadata = true and no topic schema
  schema = jsonencode([
    { name = "subscription_name", type = "STRING", mode = "NULLABLE" },
    { name = "message_id", type = "STRING", mode = "NULLABLE" },
    { name = "publish_time", type = "TIMESTAMP", mode = "NULLABLE" },
    { name = "data", type = "STRING", mode = "NULLABLE" }, # JSON text; query with JSON_VALUE(data, "$.type")
    { name = "attributes", type = "STRING", mode = "NULLABLE" },
  ])
}

resource "google_bigquery_table" "tariff_kb" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.this.dataset_id
  table_id            = var.kb_table_id
  deletion_protection = var.deletion_protection
  labels              = var.labels

  schema = jsonencode([
    { name = "id", type = "STRING", mode = "REQUIRED" },
    { name = "text", type = "STRING", mode = "NULLABLE" },
    { name = "metadata", type = "STRING", mode = "NULLABLE" },
    { name = "embedding", type = "FLOAT64", mode = "REPEATED" },
  ])
}

# Vector index (IVF, cosine). BigQuery only builds it once the table is large enough; until then
# VECTOR_SEARCH falls back to brute force, which is exact and fast at KB scale.
resource "google_bigquery_job" "kb_vector_index" {
  count    = var.create_vector_index ? 1 : 0
  project  = var.project_id
  location = var.location
  job_id   = "cargamesh_kb_vector_index_${substr(sha1("${var.dataset_id}.${var.kb_table_id}"), 0, 10)}"

  query {
    query              = <<-SQL
      CREATE VECTOR INDEX IF NOT EXISTS kb_embedding_idx
      ON `${var.project_id}.${var.dataset_id}.${var.kb_table_id}`(embedding)
      OPTIONS (index_type = 'IVF', distance_type = 'COSINE')
    SQL
    use_legacy_sql     = false
    create_disposition = ""
    write_disposition  = ""
  }

  depends_on = [google_bigquery_table.tariff_kb]

  lifecycle {
    ignore_changes = all
  }
}

resource "google_bigquery_dataset_iam_member" "editors" {
  for_each   = toset(var.editor_members)
  project    = var.project_id
  dataset_id = google_bigquery_dataset.this.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = each.value
}

resource "google_bigquery_table_iam_member" "events_writer" {
  for_each   = toset(var.events_writer_members)
  project    = var.project_id
  dataset_id = google_bigquery_dataset.this.dataset_id
  table_id   = google_bigquery_table.run_events.table_id
  role       = "roles/bigquery.dataEditor"
  member     = each.value
}
