project_id       = "your-gcp-project-id"
region           = "us-central1"
environment      = "prod"
service_name     = "meal-planner-api"
container_image  = "us-central1-docker.pkg.dev/your-gcp-project-id/meal-planner/meal-planner-api:latest"
gemini_model     = "gemini-4-neon"
min_instances    = 1
enable_cloud_dlp = true
