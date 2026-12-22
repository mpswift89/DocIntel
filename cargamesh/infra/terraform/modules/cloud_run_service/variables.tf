variable "project_id" { type = string }
variable "region" { type = string }
variable "name" { type = string }
variable "image" { type = string }
variable "service_account_email" { type = string }

variable "port" {
  type    = number
  default = 8080
}

variable "env" {
  description = "Plain environment variables."
  type        = map(string)
  default     = {}
}

variable "secret_env" {
  description = "ENV_NAME => Secret Manager secret id (latest version)."
  type        = map(string)
  default     = {}
}

variable "invoker_members" {
  description = "IAM members allowed to invoke the service (service accounts of callers)."
  type        = list(string)
  default     = []
}

variable "allow_unauthenticated" {
  type    = bool
  default = false
}

variable "ingress" {
  type    = string
  default = "INGRESS_TRAFFIC_ALL"
}

variable "health_path" {
  type    = string
  default = "/healthz"
}

variable "cpu" {
  type    = string
  default = "1"
}

variable "memory" {
  type    = string
  default = "512Mi"
}

variable "cpu_idle" {
  description = "false keeps CPU allocated between requests (needed for background batch workers and streams)."
  type        = bool
  default     = true
}

variable "min_instances" {
  type    = number
  default = 0
}

variable "max_instances" {
  type    = number
  default = 5
}

variable "concurrency" {
  type    = number
  default = 80
}

variable "request_timeout_s" {
  description = "Upper bound for SSE / WebSocket connections."
  type        = number
  default     = 300
}

variable "session_affinity" {
  type    = bool
  default = false
}

variable "cloudsql_instances" {
  type    = list(string)
  default = []
}

variable "labels" {
  type    = map(string)
  default = {}
}

variable "deletion_protection" {
  type    = bool
  default = false
}
