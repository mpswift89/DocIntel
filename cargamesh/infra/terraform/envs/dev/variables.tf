variable "project_id" { type = string }

variable "region" {
  type    = string
  default = "us-east1"
}

variable "env" {
  type    = string
  default = "dev"
}

variable "bq_location" {
  type    = string
  default = "US"
}

variable "image_tag" {
  description = "Tag Cloud Build pushed. Empty = Google's placeholder image until the first build."
  type        = string
  default     = ""
}

variable "llm_profile" {
  description = "gcp-vertex routes rules -> Gemini flash -> Gemini pro."
  type        = string
  default     = "gcp-vertex"
}

variable "crm_adapter" {
  description = "local_mock = the bundled crm-api on Cloud Run; generic_rest_crm = a vendor CRM via crm_mapping_file."
  type        = string
  default     = "local_mock"
}

variable "crm_mapping_file" {
  type    = string
  default = ""
}

variable "external_crm_url" {
  description = "Base URL of a vendor CRM when crm_adapter = generic_rest_crm."
  type        = string
  default     = ""
}

variable "enable_cloudsql" {
  description = "Postgres for crm-api + run store. false = SQLite on the container (ephemeral; demos only)."
  type        = bool
  default     = true
}

variable "public_dashboard" {
  description = <<-EOT
    true lets browsers reach the web dashboard and, through it, the orchestrator. Both still ask for a CRM sign-in
    (services/orchestrator/src/orchestrator/auth.py). false: only the Mac app is used, and Cloud Run IAM blocks both.
  EOT
  type        = bool
  default     = false
}

variable "orchestrator_min_instances" {
  description = "Keep >= 1 so in-flight batch fan-out and live streams are not starved by scale-to-zero."
  type        = number
  default     = 1
}

variable "crm_public" {
  description = "Expose the CRM server to the internet for the macOS app (app-level auth). false = IAM invokers only."
  type        = bool
  default     = true
}
