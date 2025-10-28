#!/bin/bash
set -e

# Configuration
PROJECT_ID="your-project-id"
REGION="asia-south1"
SERVICE_NAME="mgnrega-backend"
DB_INSTANCE="mgnrega-db"

# Enable required APIs
echo "Enabling required GCP APIs..."
gcloud services enable \
  run.googleapis.com \
  sql-component.googleapis.com \
  redis.googleapis.com \
  secretmanager.googleapis.com \
  cloudbuild.googleapis.com

# Create Cloud SQL instance if not exists
echo "Setting up Cloud SQL..."
gcloud sql instances describe $DB_INSTANCE || \
gcloud sql instances create $DB_INSTANCE \
  --database-version=POSTGRES_15 \
  --region=$REGION \
  --tier=db-f1-micro \
  --storage-size=10GB \
  --backup-start-time=02:00 \
  --availability-type=zonal \
  --storage-type=SSD

# Create database
echo "Creating database..."
gcloud sql databases create mgnrega \
  --instance=$DB_INSTANCE

# Create Redis instance
echo "Setting up Redis..."
gcloud redis instances create mgnrega-cache \
  --size=1 \
  --region=$REGION \
  --redis-version=redis_7_0 \
  --tier=basic

# Build and push Docker image
echo "Building and pushing Docker image..."
docker build -t "gcr.io/$PROJECT_ID/$SERVICE_NAME:latest" -f Dockerfile.prod .
docker push "gcr.io/$PROJECT_ID/$SERVICE_NAME:latest"

# Deploy to Cloud Run
echo "Deploying to Cloud Run..."
gcloud run deploy $SERVICE_NAME \
  --image="gcr.io/$PROJECT_ID/$SERVICE_NAME:latest" \
  --region=$REGION \
  --platform=managed \
  --allow-unauthenticated \
  --set-env-vars="ENVIRONMENT=production" \
  --set-secrets="DATABASE_URL=mgnrega-db-credentials:database_url,REDIS_URL=mgnrega-redis-credentials:redis_url" \
  --service-account="$SERVICE_NAME-sa@$PROJECT_ID.iam.gserviceaccount.com"

echo "Deployment completed successfully!"