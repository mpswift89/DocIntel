variable "project_id" { type = string }
variable "prefix" { type = string }
variable "orchestrator_url" { type = string }

variable "push_service_account_email" { type = string }

variable "push_service_account_id" {
  description = "Fully-qualified id (projects/.../serviceAccounts/...) of the push SA."
  type        = string
}

variable "push_audience" {
  description = "OIDC audience the orchestrator verifies (PUBSUB_PUSH_AUDIENCE)."
  type        = string
}

variable "events_table_id" {
  description = "BigQuery table for run.events, as project.dataset.table."
  type        = string
}

variable "publisher_members" {
  type    = list(string)
  default = []
}

variable "labels" {
  type    = map(string)
  default = {}
}
