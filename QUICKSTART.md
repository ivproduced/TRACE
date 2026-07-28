# TRACE Quick Start

Get TRACE up and running in minutes!

## Prerequisites

- Python 3.11 or higher
- Node.js 20 or higher
- Google AI API Key (for Gemini)

## Setup Steps

### 1. Get Google AI API Key

1. Go to [Google AI Studio](https://aistudio.google.com/app/apikey)
2. Create a new API key
3. Copy the key for use in step 3

### 2. Clone and Navigate

```bash
cd "TRACE"
```

### 3. Backend Setup

```bash
# Navigate to backend
cd backend

# Create virtual environment
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Create the backend environment file
cat > .env <<'EOF'
GOOGLE_AI_API_KEY=replace_with_your_key
GEMINI_MODEL=gemini-2.5-pro
DATABASE_URL=unused
REDIS_URL=unused
SECRET_KEY=replace_with_a_random_value
ANALYSIS_API_KEY=local-analysis-key
ALLOWED_ORIGINS=http://localhost:3000
EOF
```

### 4. Frontend Setup

```bash
# Open a new terminal and navigate to frontend
cd frontend

# Install dependencies
npm install

# Point the browser bundle at the local backend
cat > .env.local <<'EOF'
NEXT_PUBLIC_API_URL=http://localhost:8000
EOF
```

### 5. Run the Application

**Terminal 1 - Backend:**
```bash
cd backend
source venv/bin/activate  # If not already activated
uvicorn app.main:app --reload
```

The backend will start at `http://localhost:8000`

**Terminal 2 - Frontend:**
```bash
cd frontend
npm run dev
```

The frontend will start at `http://localhost:3000`

### 6. Use the Application

1. Open your browser to `http://localhost:3000` and sign in
2. Define the NIST assessment scope
3. Upload evidence and enter `local-analysis-key` when prompted
4. Review the compliance findings and human-review warnings
5. Download OSCAL artifacts

## 🐳 Docker Quick Start (Alternative)

If you prefer using Docker:

```bash
# Create backend/.env using the values from Backend Setup above

# Start all services
docker-compose up
```

Access the application at `http://localhost:3000`

## Sample Test Files

For testing, you can use:
- Sample security policy PDFs
- Screenshots of cloud console configurations
- Network diagram images
- Configuration files (JSON, YAML)

The system works best with multiple complementary evidence files.

## Troubleshooting

**Backend won't start:**
- Verify Python version: `python --version` (should be 3.11+)
- Check that all dependencies installed: `pip list`
- Ensure Google AI API key is set in `.env`

**Frontend won't start:**
- Verify Node.js version: `node --version` (should be 18+)
- Try deleting `node_modules` and reinstalling: `rm -rf node_modules && npm install`
- Check that `.env.local` points to `http://localhost:8000`

**API connection errors:**
- Ensure backend is running on port 8000
- Check CORS settings in backend if accessing from different origin

## Next Steps

- Review [PROJECT_STRUCTURE.md](docs/PROJECT_STRUCTURE.md) for the application layout
- Read [API.md](docs/API.md) for endpoint and authorization details
- Use [deploy/gcp/README.md](deploy/gcp/README.md) for the supported production deployment

## 📧 Support

For issues or questions, please check the documentation or create an issue in the repository.
