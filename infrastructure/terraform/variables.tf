variable "project_id" {
  description = "GCP Project ID"
  type        = string
}

variable "region" {
  description = "GCP Region"
  type        = string
  default     = "asia-south1"
}

variable "domain" {
  description = "Primary domain for the application"
  type        = string
}

variable "notification_channel_id" {
  description = "Monitoring notification channel ID"
  type        = string
}