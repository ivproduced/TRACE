#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-us-central1}"
REPOSITORY="${REPOSITORY:-trace}"
BACKEND_SERVICE="${BACKEND_SERVICE:-trace-backend}"
FRONTEND_SERVICE="${FRONTEND_SERVICE:-trace-frontend}"
ADDITIONAL_ALLOWED_ORIGINS="${ADDITIONAL_ALLOWED_ORIGINS:-}"
RUNTIME_SERVICE_ACCOUNT="trace-runtime@${PROJECT_ID}.iam.gserviceaccount.com"
TAG="${TAG:-$(date -u +%Y%m%d-%H%M%S)}"
REGISTRY="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPOSITORY}"
BACKEND_IMAGE="${REGISTRY}/backend:${TAG}"
FRONTEND_IMAGE="${REGISTRY}/frontend:${TAG}"

if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
  echo "Set PROJECT_ID or run: gcloud config set project PROJECT_ID" >&2
  exit 1
fi

for command_name in gcloud openssl; do
  if ! command -v "${command_name}" >/dev/null 2>&1; then
    echo "Required command not found: ${command_name}" >&2
    exit 1
  fi
done

cd "${ROOT_DIR}"
gcloud config set project "${PROJECT_ID}" >/dev/null

echo "Enabling Google Cloud APIs..."
gcloud services enable \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com \
  iam.googleapis.com \
  run.googleapis.com \
  secretmanager.googleapis.com

if ! gcloud artifacts repositories describe "${REPOSITORY}" --location "${REGION}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${REPOSITORY}" \
    --location "${REGION}" \
    --repository-format docker \
    --description "TRACE application images"
fi

if ! gcloud iam service-accounts describe "${RUNTIME_SERVICE_ACCOUNT}" >/dev/null 2>&1; then
  gcloud iam service-accounts create trace-runtime \
    --display-name "TRACE Cloud Run runtime"
fi

ensure_secret() {
  local secret_name="$1"
  if ! gcloud secrets describe "${secret_name}" >/dev/null 2>&1; then
    gcloud secrets create "${secret_name}" --replication-policy automatic
  fi
}

ensure_secret trace-google-ai-api-key
ensure_secret trace-secret-key
ensure_secret trace-analysis-api-key
ensure_secret trace-frontend-auth-secret

if [[ -n "${GOOGLE_AI_API_KEY:-}" ]]; then
  printf '%s' "${GOOGLE_AI_API_KEY}" | \
    gcloud secrets versions add trace-google-ai-api-key --data-file=- >/dev/null
fi

if [[ -z "$(gcloud secrets versions list trace-google-ai-api-key --filter='state=ENABLED' --limit=1 --format='value(name)')" ]]; then
  echo "Secret trace-google-ai-api-key has no enabled version." >&2
  echo "Add one securely, then rerun this script:" >&2
  echo "  read -rs GOOGLE_AI_API_KEY" >&2
  echo "  printf '%s' \"\${GOOGLE_AI_API_KEY}\" | gcloud secrets versions add trace-google-ai-api-key --data-file=-" >&2
  exit 1
fi

if [[ -z "$(gcloud secrets versions list trace-secret-key --filter='state=ENABLED' --limit=1 --format='value(name)')" ]]; then
  openssl rand -hex 32 | tr -d '\n' | \
    gcloud secrets versions add trace-secret-key --data-file=- >/dev/null
fi

if [[ -z "$(gcloud secrets versions list trace-analysis-api-key --filter='state=ENABLED' --limit=1 --format='value(name)')" ]]; then
  openssl rand -hex 32 | tr -d '\n' | \
    gcloud secrets versions add trace-analysis-api-key --data-file=- >/dev/null
fi

if [[ -z "$(gcloud secrets versions list trace-frontend-auth-secret --filter='state=ENABLED' --limit=1 --format='value(name)')" ]]; then
  openssl rand -hex 32 | tr -d '\n' | \
    gcloud secrets versions add trace-frontend-auth-secret --data-file=- >/dev/null
fi

for secret_name in trace-google-ai-api-key trace-secret-key trace-analysis-api-key trace-frontend-auth-secret; do
  gcloud secrets add-iam-policy-binding "${secret_name}" \
    --member "serviceAccount:${RUNTIME_SERVICE_ACCOUNT}" \
    --role roles/secretmanager.secretAccessor >/dev/null
done

echo "Building backend image ${BACKEND_IMAGE}..."
gcloud builds submit backend --tag "${BACKEND_IMAGE}"

echo "Deploying backend..."
gcloud run deploy "${BACKEND_SERVICE}" \
  --image "${BACKEND_IMAGE}" \
  --region "${REGION}" \
  --service-account "${RUNTIME_SERVICE_ACCOUNT}" \
  --allow-unauthenticated \
  --port 8080 \
  --cpu 2 \
  --memory 2Gi \
  --timeout 3600 \
  --concurrency 8 \
  --max-instances 1 \
  --set-env-vars "ENVIRONMENT=production,DEBUG=False,GEMINI_MODEL=gemini-2.5-pro,DATABASE_URL=unused,REDIS_URL=unused,GCS_PROJECT_ID=${PROJECT_ID},ALLOWED_ORIGINS=https://placeholder.invalid" \
  --set-secrets "GOOGLE_AI_API_KEY=trace-google-ai-api-key:latest,SECRET_KEY=trace-secret-key:latest,ANALYSIS_API_KEY=trace-analysis-api-key:latest"

BACKEND_URL="$(gcloud run services describe "${BACKEND_SERVICE}" --region "${REGION}" --format='value(status.url)')"

echo "Building frontend image ${FRONTEND_IMAGE}..."
gcloud builds submit . \
  --config deploy/gcp/cloudbuild-frontend.yaml \
  --substitutions "_IMAGE=${FRONTEND_IMAGE},_NEXT_PUBLIC_API_URL=${BACKEND_URL}"

echo "Deploying frontend..."
gcloud run deploy "${FRONTEND_SERVICE}" \
  --image "${FRONTEND_IMAGE}" \
  --region "${REGION}" \
  --service-account "${RUNTIME_SERVICE_ACCOUNT}" \
  --allow-unauthenticated \
  --port 8080 \
  --cpu 1 \
  --memory 512Mi \
  --concurrency 80 \
  --max-instances 5 \
  --set-env-vars "TRACE_AUTH_USERNAME=Treasury26,TRACE_AUTH_PASSWORD_HASH=57e7e10d40c6698d17e2eb927d4d0c161b9124b12b2f667547e1f9972aed0bf7" \
  --set-secrets "TRACE_AUTH_SECRET=trace-frontend-auth-secret:latest"

FRONTEND_URL="$(gcloud run services describe "${FRONTEND_SERVICE}" --region "${REGION}" --format='value(status.url)')"
ALLOWED_ORIGINS="${FRONTEND_URL}"
if [[ -n "${ADDITIONAL_ALLOWED_ORIGINS}" ]]; then
  ALLOWED_ORIGINS="${ALLOWED_ORIGINS},${ADDITIONAL_ALLOWED_ORIGINS}"
fi

echo "Restricting backend CORS to ${ALLOWED_ORIGINS}..."
gcloud run services update "${BACKEND_SERVICE}" \
  --region "${REGION}" \
  --update-env-vars "^@^ALLOWED_ORIGINS=${ALLOWED_ORIGINS}" >/dev/null

echo
echo "TRACE deployment complete"
echo "Frontend: ${FRONTEND_URL}"
echo "Backend:  ${BACKEND_URL}"
echo "Health:   ${BACKEND_URL}/health"