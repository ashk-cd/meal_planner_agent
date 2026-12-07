variable "project_id" {
  description = "GCP project ID for deployment."
  type        = string
}

variable "region" {
  description = "Primary GCP region for Cloud Run, Firestore, and Artifact Registry."
  type        = string
  default     = "us-central1"
}

variable "environment" {
  description = "Deployment environment (dev, staging, prod)."
  type        = string
  default     = "dev"
}

variable "service_name" {
  description = "Cloud Run service name."
  type        = string
  default     = "meal-planner-api"
}

variable "container_image" {
  description = "Immutable container image URI in Artifact Registry."
  type        = string
}

variable "gemini_model" {
  description = "Vertex AI Gemini model ID."
  type        = string
  default     = "gemini-4-neon"
}

variable "memory_bank_agent_engine_id" {
  description = "Optional Vertex AI Agent Engine ID for Memory Bank consolidation."
  type        = string
  default     = ""
}

variable "min_instances" {
  description = "Minimum Cloud Run instances (0 for dev scale-to-zero, 1 for prod)."
  type        = number
  default     = 0
}

variable "enable_cloud_dlp" {
  description = "Enable Google Cloud DLP active PII redaction."
  type        = bool
  default     = true
}
