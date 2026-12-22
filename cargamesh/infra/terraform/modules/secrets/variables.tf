variable "project_id" { type = string }

variable "secrets" {
  description = "secret id => members allowed to read it"
  type        = map(list(string))
}

variable "manage_values" {
  description = "Generate random initial values with Terraform."
  type        = bool
  default     = true
}

variable "labels" {
  type    = map(string)
  default = {}
}
