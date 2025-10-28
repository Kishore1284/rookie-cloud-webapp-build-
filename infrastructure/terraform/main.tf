terraform {
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 4.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# Cloud Run Service - Backend API
resource "google_cloud_run_service" "backend" {
  name     = "mgnrega-backend"
  location = var.region

  template {
    metadata {
      annotations = {
        "autoscaling.knative.dev/maxScale" = "50"
        "autoscaling.knative.dev/minScale" = "1"
        "run.googleapis.com/execution-environment" = "gen2"
      }
    }
    
    spec {
      containers {
        image = "gcr.io/${var.project_id}/mgnrega-backend:latest"
        
        resources {
          limits = {
            cpu    = "1000m"
            memory = "1Gi"
          }
        }

        env {
          name = "DATABASE_URL"
          value_from {
            secret_key_ref {
              name = google_secret_manager_secret.db_url.secret_id
              key  = "latest"
            }
          }
        }

        env {
          name = "REDIS_HOST"
          value = google_redis_instance.cache.host
        }

        startup_probe {
          http_get {
            path = "/health"
          }
          initial_delay_seconds = 10
          period_seconds = 5
          failure_threshold = 3
        }
      }
    }
  }

  traffic {
    percent         = 100
    latest_revision = true
  }
}

# Cloud SQL Instance
resource "google_sql_database_instance" "main" {
  name             = "mgnrega-db"
  database_version = "POSTGRES_15"
  region          = var.region
  deletion_protection = true

  settings {
    tier = "db-f1-micro"
    
    backup_configuration {
      enabled = true
      start_time = "02:00"
      point_in_time_recovery_enabled = true
    }
    
    maintenance_window {
      day  = 7  # Sunday
      hour = 2  # 2 AM
    }

    insights_config {
      query_insights_enabled = true
      query_string_length = 1024
      record_application_tags = true
      record_client_address = true
    }

    ip_configuration {
      ipv4_enabled = true
      require_ssl = true
    }
  }
}

# Redis Instance
resource "google_redis_instance" "cache" {
  name           = "mgnrega-cache"
  memory_size_gb = 1
  region         = var.region
  
  redis_version  = "REDIS_7_0"
  tier           = "BASIC"
  
  maintenance_policy {
    weekly_maintenance_window {
      day = "SUNDAY"
      start_time {
        hours = 2
        minutes = 0
      }
    }
  }

  auth_enabled = true
}

# Cloud Storage for static assets
resource "google_storage_bucket" "assets" {
  name     = "${var.project_id}-assets"
  location = var.region
  
  uniform_bucket_level_access = true
  
  cors {
    origin          = ["https://${var.domain}"]
    method          = ["GET"]
    response_header = ["Content-Type"]
    max_age_seconds = 3600
  }

  versioning {
    enabled = true
  }
}

# Cloud CDN
resource "google_compute_backend_bucket" "assets_backend" {
  name        = "assets-backend"
  bucket_name = google_storage_bucket.assets.name
  enable_cdn  = true
}

# Secret Manager for sensitive data
resource "google_secret_manager_secret" "db_url" {
  secret_id = "database-url"
  
  replication {
    automatic = true
  }
}

# Cloud Monitoring Alert Policies
resource "google_monitoring_alert_policy" "high_error_rate" {
  display_name = "High Error Rate Alert"
  combiner     = "OR"
  
  conditions {
    display_name = "Error rate > 1%"
    condition_threshold {
      filter          = "resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"${google_cloud_run_service.backend.name}\" AND metric.type=\"run.googleapis.com/request_count\""
      duration        = "300s"
      comparison     = "COMPARISON_GT"
      threshold_value = 0.01
    }
  }

  notification_channels = [var.notification_channel_id]
}

# IAM for service connections
resource "google_project_iam_member" "cloud_run_sql" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_cloud_run_service.backend.template[0].spec[0].service_account_name}"
}

resource "google_project_iam_member" "cloud_run_secrets" {
  project = var.project_id
  role    = "roles/secretmanager.secretAccessor"
  member  = "serviceAccount:${google_cloud_run_service.backend.template[0].spec[0].service_account_name}"
}