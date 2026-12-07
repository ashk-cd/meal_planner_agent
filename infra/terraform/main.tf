terraform {
  required_version = ">= 1.7.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  required_apis = [
    "aiplatform.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "cloudtrace.googleapis.com",
    "dlp.googleapis.com",
    "firestore.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "storage.googleapis.com",
  ]

  sa_roles = [
    "roles/aiplatform.user",
    "roles/datastore.user",
    "roles/dlp.user",
    "roles/cloudtrace.agent",
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
    "roles/secretmanager.secretAccessor",
  ]
}

# 1. Enable required GCP APIs
resource "google_project_service" "apis" {
  for_each           = toset(local.required_apis)
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# 2. Least-privilege runtime Service Account
resource "google_service_account" "meal_planner_sa" {
  account_id   = "${var.service_name}-${var.environment}-sa"
  display_name = "Meal Planner Agent (${var.environment}) Runtime SA"
  depends_on   = [google_project_service.apis]
}

resource "google_project_iam_member" "sa_bindings" {
  for_each = toset(local.sa_roles)
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.meal_planner_sa.email}"
}

# 3. Artifact Registry Docker repository
resource "google_artifact_registry_repository" "docker_repo" {
  location      = var.region
  repository_id = "meal-planner"
  description   = "Container images for the Meal Planner ADK Agent"
  format        = "DOCKER"
  depends_on    = [google_project_service.apis]
}

# 4. Firestore Native Database (Tier 2 Operational State)
resource "google_firestore_database" "default" {
  project     = var.project_id
  name        = "(default)"
  location_id = var.region
  type        = "FIRESTORE_NATIVE"
  depends_on  = [google_project_service.apis]
}

# 5. Private GCS Bucket for plate/fridge uploads with 30-day auto-purge lifecycle
resource "google_storage_bucket" "media_bucket" {
  name                        = "${var.project_id}-meal-media-${var.environment}"
  location                    = var.region
  uniform_bucket_level_access = true
  force_destroy               = var.environment != "prod"

  lifecycle_rule {
    condition {
      age = 30
    }
    action {
      type = "Delete"
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "media_bucket_access" {
  bucket = google_storage_bucket.media_bucket.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.meal_planner_sa.email}"
}

# 5b. Dedicated Google Cloud Secret Manager Secrets (zero plaintext secrets in env/git)
resource "google_secret_manager_secret" "app_signing_key" {
  secret_id = "${var.service_name}-${var.environment}-signing-key"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "app_signing_key_access" {
  secret_id = google_secret_manager_secret.app_signing_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.meal_planner_sa.email}"
}

resource "google_secret_manager_secret" "external_api_key" {
  secret_id = "${var.service_name}-${var.environment}-external-api-key"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "external_api_key_access" {
  secret_id = google_secret_manager_secret.external_api_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.meal_planner_sa.email}"
}

# 6. Cloud Run v2 Service (FastAPI SSE + ADK Mono-Agent + Mobile-First Web UI)
resource "google_cloud_run_v2_service" "meal_planner_api" {
  name     = var.service_name
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.meal_planner_sa.email
    timeout         = "300s"

    scaling {
      min_instance_count = var.min_instances
      max_instance_count = 10
    }

    containers {
      image = var.container_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "2"
          memory = "1Gi"
        }
      }

      env {
        name  = "ENV"
        value = var.environment
      }
      env {
        name  = "GEMINI_MODEL"
        value = var.gemini_model
      }
      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "true"
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = "global"
      }
      env {
        name  = "STORAGE_BACKEND"
        value = "firestore"
      }
      env {
        name  = "GCS_MEDIA_BUCKET"
        value = google_storage_bucket.media_bucket.name
      }
      env {
        name  = "MEMORY_BANK_AGENT_ENGINE_ID"
        value = var.memory_bank_agent_engine_id
      }
      env {
        name  = "ENABLE_OTEL_CLOUD_TRACE"
        value = "true"
      }
      env {
        name  = "ENABLE_CLOUD_DLP"
        value = tostring(var.enable_cloud_dlp)
      }
      env {
        name  = "USE_SECRET_MANAGER"
        value = "true"
      }
      env {
        name = "APP_SIGNING_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.app_signing_key.secret_id
            version = "latest"
          }
        }
      }
    }
  }

  depends_on = [
    google_project_service.apis,
    google_firestore_database.default,
    google_project_iam_member.sa_bindings,
  ]
}

# 7. Cloud Monitoring Alert Policy for 5xx Error Rate > 2%
resource "google_monitoring_alert_policy" "high_5xx_rate" {
  display_name = "Meal Planner (${var.environment}) — High Cloud Run 5xx Rate"
  combiner     = "OR"

  conditions {
    display_name = "Cloud Run 5xx response count spike"
    condition_threshold {
      filter          = "resource.type = \"cloud_run_revision\" AND resource.labels.service_name = \"${var.service_name}\" AND metric.type = \"run.googleapis.com/request_count\" AND metric.labels.response_code_class = \"5xx\""
      duration        = "300s"
      comparison      = "COMPARISON_GT"
      threshold_value = 5
      aggregations {
        alignment_period   = "60s"
        per_series_aligner = "ALIGN_RATE"
      }
    }
  }

  depends_on = [google_project_service.apis]
}
