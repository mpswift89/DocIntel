output "connection_name" { value = google_sql_database_instance.this.connection_name }
output "url_secret_ids" { value = { for k, s in google_secret_manager_secret.url : k => s.secret_id } }
