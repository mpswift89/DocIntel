output "emails" {
  value = { for k, sa in google_service_account.this : k => sa.email }
}

output "members" {
  value = { for k, sa in google_service_account.this : k => "serviceAccount:${sa.email}" }
}

output "ids" {
  value = { for k, sa in google_service_account.this : k => sa.id }
}
