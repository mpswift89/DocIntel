variable "project_id" { type = string }

variable "dataset_id" {
  type    = string
  default = "cargamesh"
}

variable "location" {
  type    = string
  default = "US"
}

variable "kb_table_id" {
  type    = string
  default = "tariff_kb"
}

variable "create_vector_index" {
  type    = bool
  default = true
}

variable "editor_members" {
  description = "Members that read/write KB tables (mcp-tariff-kb)."
  type        = list(string)
  default     = []
}

variable "events_writer_members" {
  description = "Members that write run_events (the Pub/Sub service agent)."
  type        = list(string)
  default     = []
}

variable "deletion_protection" {
  type    = bool
  default = true
}

variable "delete_contents_on_destroy" {
  type    = bool
  default = false
}

variable "labels" {
  type    = map(string)
  default = {}
}
