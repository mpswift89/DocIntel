output "dataset_id" { value = google_bigquery_dataset.this.dataset_id }
output "run_events_table" { value = "${var.project_id}.${google_bigquery_dataset.this.dataset_id}.${google_bigquery_table.run_events.table_id}" }
output "kb_table" { value = google_bigquery_table.tariff_kb.table_id }
