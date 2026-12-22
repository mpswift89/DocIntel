# Topics the app publishes to (names follow PubSubEventBus: "<prefix>-<topic with dots as dashes>"):
#   package.ingest -> push subscription to the orchestrator's /internal/pubsub/push (OIDC-authenticated)
#   run.events     -> BigQuery subscription (agent trajectories / audit analytics, no code needed)

locals {
  ingest_topic = "${var.prefix}-package-ingest"
  events_topic = "${var.prefix}-run-events"
}

resource "google_pubsub_topic" "ingest" {
  project = var.project_id
  name    = local.ingest_topic
  labels  = var.labels
}

resource "google_pubsub_topic" "events" {
  project = var.project_id
  name    = local.events_topic
  labels  = var.labels
}

resource "google_pubsub_topic" "dead_letter" {
  project = var.project_id
  name    = "${var.prefix}-dead-letter"
  labels  = var.labels
}

resource "google_pubsub_subscription" "ingest_push" {
  project                 = var.project_id
  name                    = "${local.ingest_topic}-orchestrator"
  topic                   = google_pubsub_topic.ingest.id
  ack_deadline_seconds    = 120
  enable_message_ordering = true # ordering_key = run_id
  labels                  = var.labels

  push_config {
    push_endpoint = "${var.orchestrator_url}/internal/pubsub/push"
    oidc_token {
      service_account_email = var.push_service_account_email
      audience              = var.push_audience
    }
  }

  retry_policy {
    minimum_backoff = "5s"
    maximum_backoff = "300s"
  }

  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.dead_letter.id
    max_delivery_attempts = 5
  }
}

resource "google_pubsub_subscription" "dead_letter_pull" {
  project                    = var.project_id
  name                       = "${var.prefix}-dead-letter-inspect"
  topic                      = google_pubsub_topic.dead_letter.id
  message_retention_duration = "604800s"
  labels                     = var.labels
}

resource "google_pubsub_subscription" "events_bigquery" {
  project = var.project_id
  name    = "${local.events_topic}-bigquery"
  topic   = google_pubsub_topic.events.id
  labels  = var.labels

  bigquery_config {
    table          = var.events_table_id # project.dataset.table
    write_metadata = true                # subscription_name, message_id, publish_time, attributes
  }
}

# Pub/Sub's service agent must mint OIDC tokens for the push SA and write to BigQuery / dead letters
data "google_project" "this" {
  project_id = var.project_id
}

locals {
  pubsub_agent = "serviceAccount:service-${data.google_project.this.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}

resource "google_service_account_iam_member" "agent_token_creator" {
  service_account_id = var.push_service_account_id
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = local.pubsub_agent
}

resource "google_pubsub_topic_iam_member" "agent_dead_letter_publisher" {
  project = var.project_id
  topic   = google_pubsub_topic.dead_letter.name
  role    = "roles/pubsub.publisher"
  member  = local.pubsub_agent
}

resource "google_pubsub_subscription_iam_member" "agent_ingest_subscriber" {
  project      = var.project_id
  subscription = google_pubsub_subscription.ingest_push.name
  role         = "roles/pubsub.subscriber"
  member       = local.pubsub_agent
}

resource "google_pubsub_topic_iam_member" "publishers" {
  for_each = { for pair in setproduct([google_pubsub_topic.ingest.name, google_pubsub_topic.events.name], var.publisher_members) : "${pair[0]}|${pair[1]}" => pair }
  project  = var.project_id
  topic    = each.value[0]
  role     = "roles/pubsub.publisher"
  member   = each.value[1]
}
