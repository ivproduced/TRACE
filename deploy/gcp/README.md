# Google Cloud deployment

TRACE runs as two public Cloud Run services. Cloud Build builds both images and
stores them in Artifact Registry. Backend credentials are mounted from Secret
Manager at runtime.

## Prerequisites

- A Google Cloud project with billing enabled
- `gcloud` authenticated with permission to manage Cloud Run, Cloud Build,
  Artifact Registry, IAM, and Secret Manager
- A Google AI API key for Gemini

Set the target project and add the Gemini key without putting it in shell
history:

```bash
gcloud auth login
gcloud config set project YOUR_PROJECT_ID
gcloud secrets create trace-google-ai-api-key --replication-policy=automatic
read -rs GOOGLE_AI_API_KEY
printf '%s' "${GOOGLE_AI_API_KEY}" | \
  gcloud secrets versions add trace-google-ai-api-key --data-file=-
unset GOOGLE_AI_API_KEY
```

If the secret already exists, skip the `gcloud secrets create` command.

## Deploy

```bash
chmod +x deploy/gcp/deploy.sh
PROJECT_ID=YOUR_PROJECT_ID REGION=us-central1 ./deploy/gcp/deploy.sh
```

The script enables required APIs, creates the registry and runtime service
account, builds both images, deploys both services, and configures backend CORS
for the generated frontend URL. It prints the application and health-check URLs
when complete.

To deploy another revision, run the same command again. Set `TAG` to use an
explicit immutable image tag.

## Architecture and scaling

The backend currently stores analysis sessions and results in process memory;
the configured database and Redis clients are not yet used. The deployment
therefore sets `--max-instances=1` to keep each active session on one instance.
This is suitable for an initial deployment, but a new revision or instance
restart can discard in-progress and completed results.

Before increasing backend instances, move `session_registry`,
`processing_sessions`, `analysis_results`, and rate-limit state into a shared
store such as Memorystore for Redis. Cloud SQL and Memorystore are deliberately
not provisioned by this script until the application actually uses them.

## Operations

```bash
# Show service URLs
gcloud run services list --region us-central1

# Stream backend logs
gcloud run services logs tail trace-backend --region us-central1

# Roll back by image tag
gcloud run deploy trace-backend \
  --region us-central1 \
  --image us-central1-docker.pkg.dev/YOUR_PROJECT_ID/trace/backend:TAG
```

Cloud Run provides managed HTTPS for the generated URLs. Map a custom domain in
Cloud Run or place an external Application Load Balancer in front of both
services when a branded domain is required.