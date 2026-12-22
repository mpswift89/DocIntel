# CargaMesh on GCP (Phase 2). Same code as local; only configuration differs:
#   APP_ENV=gcp -> PubSubEventBus, BigQueryVectorStore (+ Vertex embeddings), GcpSecretManagerProvider,
#   Cloud Run IAM between services (ID tokens), LLM_PROFILE=gcp-vertex.

locals {
  prefix   = "cargamesh-${var.env}"
  labels   = { app = "cargamesh", env = var.env, managed-by = "terraform" }
  registry = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
  image = { for s in ["crm-api", "mcp-crm-read", "mcp-crm-write", "mcp-tariff-kb", "orchestrator", "crm-dashboard"] :
  s => var.image_tag == "" ? "us-docker.pkg.dev/cloudrun/container/hello" : "${local.registry}/${s}:${var.image_tag}" }
  push_audience = "${local.prefix}-pubsub-push"
  sa            = module.iam.emails
  member        = module.iam.members

  base_env = {
    APP_ENV             = "gcp"
    GCP_PROJECT         = var.project_id
    GCP_REGION          = var.region
    LOG_LEVEL           = "INFO"
    PUBSUB_TOPIC_PREFIX = "cargamesh-${var.env}"
    BQ_DATASET          = module.bigquery.dataset_id
  }
  crm_url = var.crm_adapter == "local_mock" ? module.crm_api.uri : var.external_crm_url
  crm_env = merge({ CRM_ADAPTER = var.crm_adapter, CRM_API_URL = local.crm_url },
  var.crm_mapping_file == "" ? {} : { CRM_MAPPING_FILE = var.crm_mapping_file })
}

# ------------------------------------------------------------------------------------ platform
resource "google_project_service" "apis" {
  for_each = toset([
    "run.googleapis.com", "artifactregistry.googleapis.com", "cloudbuild.googleapis.com", "pubsub.googleapis.com",
    "bigquery.googleapis.com", "secretmanager.googleapis.com", "aiplatform.googleapis.com", "sqladmin.googleapis.com",
    "iam.googleapis.com", "iamcredentials.googleapis.com", "logging.googleapis.com", "cloudtrace.googleapis.com",
  ])
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "images" {
  project       = var.project_id
  location      = var.region
  repository_id = "cargamesh"
  format        = "DOCKER"
  labels        = local.labels

  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 20
    }
  }

  depends_on = [google_project_service.apis]
}

module "iam" {
  source     = "../../modules/iam"
  project_id = var.project_id
  prefix     = "cm-${var.env}"
  depends_on = [google_project_service.apis]
}

module "secrets" {
  source     = "../../modules/secrets"
  project_id = var.project_id
  labels     = local.labels
  secrets = {
    HITL_SIGNING_KEY = [local.member["orchestrator"], local.member["mcp-crm-write"]]
    CRM_API_KEY      = [local.member["orchestrator"], local.member["mcp-crm-read"], local.member["mcp-crm-write"], local.member["crm-api"]]
    CRM_DATA_KEY     = [local.member["crm-api"]]                               # Fernet key encrypting the company's DGII .p12 at rest
    SERVICE_TOKEN    = [local.member["orchestrator"], local.member["crm-api"]] # CRM -> orchestrator (X-Service-Token)
  }
  depends_on = [google_project_service.apis]
}

module "cloudsql" {
  count      = var.enable_cloudsql ? 1 : 0
  source     = "../../modules/cloudsql"
  project_id = var.project_id
  region     = var.region
  name       = "${local.prefix}-pg"
  labels     = local.labels
  url_secrets = {
    CRM_DATABASE_URL = { database = "crm", readers = [local.member["crm-api"]] }
    RUN_STORE_URL    = { database = "runs", readers = [local.member["orchestrator"]] }
  }
  depends_on = [google_project_service.apis]
}

module "bigquery" {
  source                = "../../modules/bigquery"
  project_id            = var.project_id
  location              = var.bq_location
  dataset_id            = "cargamesh_${var.env}"
  labels                = local.labels
  editor_members        = [local.member["mcp-tariff-kb"]]
  events_writer_members = ["serviceAccount:service-${data.google_project.this.number}@gcp-sa-pubsub.iam.gserviceaccount.com"]
  depends_on            = [google_project_service.apis]
}

data "google_project" "this" {
  project_id = var.project_id
}

# ------------------------------------------------------------------------------------ services
module "crm_api" {
  source                = "../../modules/cloud_run_service"
  project_id            = var.project_id
  region                = var.region
  name                  = "${local.prefix}-crm-api"
  image                 = local.image["crm-api"]
  port                  = 8080
  service_account_email = local.sa["crm-api"]
  labels                = local.labels
  # Deterministic Cloud Run URL (avoids a dependency cycle: the orchestrator also points at this service).
  env = merge(local.base_env, {
    ORCHESTRATOR_URL = "https://${local.prefix}-orchestrator-${data.google_project.this.number}.${var.region}.run.app"
    CRM_AUTO_MIGRATE = "false" # migrations run as a release step: `crm-admin migrate` (see docs/crm/RUNBOOK.md)
  })
  secret_env = merge({ CRM_API_KEY = module.secrets.ids["CRM_API_KEY"], CRM_DATA_KEY = module.secrets.ids["CRM_DATA_KEY"], SERVICE_TOKEN = module.secrets.ids["SERVICE_TOKEN"] },
  var.enable_cloudsql ? { CRM_DATABASE_URL = module.cloudsql[0].url_secret_ids["CRM_DATABASE_URL"] } : {})
  cloudsql_instances = var.enable_cloudsql ? [module.cloudsql[0].connection_name] : []
  invoker_members    = [local.member["mcp-crm-read"], local.member["mcp-crm-write"], local.member["orchestrator"]]
  max_instances      = var.enable_cloudsql ? 5 : 1 # SQLite fallback must not fan out
  # The macOS app connects over the internet; every route except /healthz and /v1/public/track requires a
  # CRM session or CRM_API_KEY, enforced by the app itself. Set crm_public=false to keep it IAM-only (VPN/IAP).
  allow_unauthenticated = var.crm_public
}

module "mcp_crm_read" {
  source                = "../../modules/cloud_run_service"
  project_id            = var.project_id
  region                = var.region
  name                  = "${local.prefix}-mcp-crm-read"
  image                 = local.image["mcp-crm-read"]
  service_account_email = local.sa["mcp-crm-read"]
  labels                = local.labels
  env                   = merge(local.base_env, local.crm_env)
  secret_env            = { CRM_API_KEY = module.secrets.ids["CRM_API_KEY"] }
  invoker_members       = [local.member["orchestrator"]]
}

module "mcp_crm_write" {
  source                = "../../modules/cloud_run_service"
  project_id            = var.project_id
  region                = var.region
  name                  = "${local.prefix}-mcp-crm-write"
  image                 = local.image["mcp-crm-write"]
  service_account_email = local.sa["mcp-crm-write"]
  labels                = local.labels
  env                   = merge(local.base_env, local.crm_env)
  secret_env = {
    CRM_API_KEY      = module.secrets.ids["CRM_API_KEY"]
    HITL_SIGNING_KEY = module.secrets.ids["HITL_SIGNING_KEY"]
  }
  invoker_members = [local.member["orchestrator"]]
}

module "mcp_tariff_kb" {
  source                = "../../modules/cloud_run_service"
  project_id            = var.project_id
  region                = var.region
  name                  = "${local.prefix}-mcp-tariff-kb"
  image                 = local.image["mcp-tariff-kb"]
  service_account_email = local.sa["mcp-tariff-kb"]
  labels                = local.labels
  memory                = "1Gi"
  env                   = merge(local.base_env, { BQ_KB_TABLE = module.bigquery.kb_table })
  invoker_members       = [local.member["orchestrator"]]
}

module "orchestrator" {
  source                = "../../modules/cloud_run_service"
  project_id            = var.project_id
  region                = var.region
  name                  = "${local.prefix}-orchestrator"
  image                 = local.image["orchestrator"]
  service_account_email = local.sa["orchestrator"]
  labels                = local.labels
  memory                = "2Gi"
  cpu                   = "2"
  cpu_idle              = false # background fan-out + SSE/WebSocket streams
  min_instances         = var.orchestrator_min_instances
  request_timeout_s     = 3600
  session_affinity      = true
  health_path           = "/healthz"
  env = merge(local.base_env, local.crm_env, {
    LLM_PROFILE                 = var.llm_profile
    MCP_TRANSPORT               = "http"
    MCP_CRM_READ_URL            = "${module.mcp_crm_read.uri}/mcp"
    MCP_CRM_WRITE_URL           = "${module.mcp_crm_write.uri}/mcp"
    MCP_TARIFF_KB_URL           = "${module.mcp_tariff_kb.uri}/mcp"
    PUBSUB_PUSH_AUDIENCE        = local.push_audience
    PUBSUB_PUSH_SERVICE_ACCOUNT = local.sa["pubsub-push"]
  })
  secret_env = merge({
    HITL_SIGNING_KEY = module.secrets.ids["HITL_SIGNING_KEY"]
    CRM_API_KEY      = module.secrets.ids["CRM_API_KEY"]
    SERVICE_TOKEN    = module.secrets.ids["SERVICE_TOKEN"]
  }, var.enable_cloudsql ? { RUN_STORE_URL = module.cloudsql[0].url_secret_ids["RUN_STORE_URL"] } : {})
  cloudsql_instances    = var.enable_cloudsql ? [module.cloudsql[0].connection_name] : []
  invoker_members       = [local.member["pubsub-push"], local.member["dashboard"], local.member["crm-api"]] # crm-api: /v1/ai proxy
  allow_unauthenticated = var.public_dashboard
}

module "dashboard" {
  source                = "../../modules/cloud_run_service"
  project_id            = var.project_id
  region                = var.region
  name                  = "${local.prefix}-dashboard"
  image                 = local.image["crm-dashboard"]
  service_account_email = local.sa["dashboard"]
  labels                = local.labels
  request_timeout_s     = 3600
  session_affinity      = true
  health_path           = "/"
  env                   = { ORCHESTRATOR_URL = module.orchestrator.uri }
  allow_unauthenticated = var.public_dashboard
}

# ------------------------------------------------------------------------------------ messaging
module "pubsub" {
  source                     = "../../modules/pubsub"
  project_id                 = var.project_id
  prefix                     = "cargamesh-${var.env}"
  labels                     = local.labels
  orchestrator_url           = module.orchestrator.uri
  push_service_account_email = local.sa["pubsub-push"]
  push_service_account_id    = module.iam.ids["pubsub-push"]
  push_audience              = local.push_audience
  events_table_id            = module.bigquery.run_events_table
  publisher_members          = [local.member["orchestrator"]]
  depends_on                 = [module.bigquery]
}
