terraform {
  required_version = ">= 1.6"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 6.0, < 8.0"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.6"
    }
  }

  # Remote state is required in practice: it holds generated secret values.
  # backend "gcs" {
  #   bucket = "my-tf-state-bucket"
  #   prefix = "cargamesh/dev"
  # }
}

provider "google" {
  project = var.project_id
  region  = var.region
}
