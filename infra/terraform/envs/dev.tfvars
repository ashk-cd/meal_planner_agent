project_id       = "your-gcp-project-id"
region           = "us-central1"
environment      = "dev"
service_name     = "meal-planner-api-dev"
container_image  = "us-central1-docker.pkg.dev/your-gcp-project-id/meal-planner/meal-planner-api:latest"
gemini_model     = "gemini-4-neon"
min_instances    = 0
enable_cloud_dlp = true
