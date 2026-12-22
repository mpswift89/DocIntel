output "dashboard_url" { value = module.dashboard.uri }
output "orchestrator_url" { value = module.orchestrator.uri }
output "mcp_urls" {
  value = {
    crm_read  = "${module.mcp_crm_read.uri}/mcp"
    crm_write = "${module.mcp_crm_write.uri}/mcp"
    tariff_kb = "${module.mcp_tariff_kb.uri}/mcp"
  }
}
output "artifact_registry" { value = local.registry }
output "bigquery_dataset" { value = module.bigquery.dataset_id }
output "topics" {
  value = {
    ingest      = module.pubsub.ingest_topic
    events      = module.pubsub.events_topic
    dead_letter = module.pubsub.dead_letter_topic
  }
}
