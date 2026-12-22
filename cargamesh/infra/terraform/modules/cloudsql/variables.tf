variable "project_id" { type = string }
variable "region" { type = string }
variable "name" { type = string }

variable "tier" {
  type    = string
  default = "db-g1-small"
}

variable "databases" {
  type    = list(string)
  default = ["crm", "runs"]
}

variable "url_secrets" {
  description = "secret id => { database, readers }"
  type = map(object({
    database = string
    readers  = list(string)
  }))
  default = {}
}

variable "high_availability" {
  type    = bool
  default = false
}

variable "deletion_protection" {
  type    = bool
  default = true
}

variable "labels" {
  type    = map(string)
  default = {}
}
