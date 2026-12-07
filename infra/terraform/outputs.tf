output "cloud_run_url" {
  description = "Live HTTPS URL for the Meal Planner Cloud Run service."
  value       = google_cloud_run_v2_service.meal_planner_api.uri
}

output "service_account_email" {
  description = "Least-privilege runtime service account email."
  value       = google_service_account.meal_planner_sa.email
}

output "media_bucket_name" {
  description = "Private GCS bucket for plate and pantry photos (30-day TTL)."
  value       = google_storage_bucket.media_bucket.name
}
