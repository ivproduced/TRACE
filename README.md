# TRACE - Traceable Risk, Artifact & Control Evaluation

![TRACE - Traceable Risk, Artifact & Control Evaluation](frontend/public/brand/trace-lockup.png)

[![Version](https://img.shields.io/badge/version-1.0.0-blue.svg)](docs/CHANGELOG.md)
[![License](https://img.shields.io/badge/license-Dual%20License-blue.svg)](LICENSE)
[![Free for Government](https://img.shields.io/badge/free-government%20%26%20non--profit-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Node](https://img.shields.io/badge/node-20%2B-green.svg)](https://nodejs.org/)

**AI-assisted compliance assessment using Google Gemini 2.5 Pro**

TRACE automates security compliance documentation by analyzing evidence artifacts, mapping controls to frameworks like NIST 800-53 Rev 5, and generating valid OSCAL artifacts—all powered by Google Gemini's multimodal AI capabilities with custom baseline creation and intelligent scope filtering.

TRACE is an independently developed public project built from public standards and synthetic or test data. It contains no government source code, nonpublic data, internal configurations, or agency architecture, and it does not represent or reproduce any agency system.

## Key Features

### Custom Baseline Builder (Primary Feature)
- **Individual Control Selection**: Select specific controls (e.g., AC-1, AC-2, AU-6) for targeted assessments
- **Family-Level Selection**: Choose entire control families (AC, AU, IA, SC, etc.)
- **Baseline Templates**: Use NIST baselines (Low: 53, Moderate: 325, High: 421, All: 1,191 controls)
- **Predefined Scopes**: Pre-configured templates (Cloud Security, Identity & Access, Data Protection, etc.)
- **Real-Time Estimates**: Dynamic processing time, token usage, and cost calculations

### Assessment Capabilities
- **Multi-format Evidence Ingestion**: PDF, DOCX, PNG, JPEG, JSON, YAML, TXT
- **Multimodal AI Analysis**: Gemini understands text, screenshots, diagrams, and configurations
- **Intelligent Control Mapping**: Automatic mapping to NIST 800-53 Rev 5 controls with evidence correlation
- **Gap Analysis & Risk Scoring**: Identify missing controls with severity-based prioritization
- **OSCAL 1.2.0 Generation**: Valid SSP components and POA&M entries
- **Remediation Planning**: Actionable tasks with platform-specific code snippets (AWS, Azure, GCP, K8s)

### Processing Modes
- **Quick Mode**: Batch validation (200 tokens/control, ~0.5s/control) - Best for initial scans
- **Smart Mode**: Selective deep reasoning (1000 tokens/control, ~1.5s/control) - Recommended for production
- **Deep Mode**: Full reasoning for all (8000 tokens/control, ~5s/control) - Comprehensive audits

## Architecture

Built with a **5-agent workflow** powered by Google Gemini 2.5 Pro:

1. **Agent 1 - Evidence Analyzer**: Multimodal extraction from documents, screenshots, and configs
2. **Agent 2 - Control Mapper & Gap Analyzer**: NIST 800-53 mapping with cross-document correlation
3. **Agent 3 - OSCAL Generator**: Structured OSCAL 1.2.0 artifact creation (SSP & POA&M)
4. **Agent 4 - NIST Validator**: Evidence validation against NIST 800-53 Rev 5 requirements and assessment objectives
5. **Agent 5 - Remediation Planner**: Deep reasoning for context-aware recommendations with implementation guides

### Optimization Features
- **Smart Prioritization**: Critical/standard/passing control tiers for differential processing
- **Batch Validation**: 10-15 controls per API call (75% token reduction)
- **Selective Deep Reasoning**: Full analysis only for high/critical gaps
- **Scope Filtering**: Process only selected controls for faster, targeted assessments

## Tech Stack

- **Backend**: FastAPI (Python 3.11+), Google Generative AI SDK
- **Frontend**: Next.js 16, React 19, TypeScript, Tailwind CSS, shadcn/ui
- **AI Model**: Google Gemini 2.5 Pro
- **Runtime State**: In-memory analysis sessions and results
- **Real-time Updates**: WebSocket processing status
- **Deployment**: Docker, Cloud Build, Artifact Registry, Cloud Run, Secret Manager

## Quick Start

### Prerequisites
- Python 3.11+
- Node.js 20+
- Google AI API key ([create one in Google AI Studio](https://aistudio.google.com/app/apikey))

### Backend Setup
```bash
cd backend
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt
cat > .env <<'EOF'
GOOGLE_AI_API_KEY=replace_with_your_key
GEMINI_MODEL=gemini-2.5-pro
DATABASE_URL=unused
REDIS_URL=unused
SECRET_KEY=replace_with_a_random_value
ANALYSIS_API_KEY=local-analysis-key
ALLOWED_ORIGINS=http://localhost:3000
EOF
uvicorn app.main:app --reload --port 8000
```

### Frontend Setup
```bash
cd frontend
npm install
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
```

Visit `http://localhost:3000`, sign in, and enter the local analysis key when
submitting evidence. Local development uses the default development login; set
`TRACE_AUTH_USERNAME`, `TRACE_AUTH_PASSWORD_HASH`, and `TRACE_AUTH_SECRET` to
override it. Production requires `TRACE_AUTH_SECRET`.

For the complete setup and deployment flows, see [QUICKSTART.md](QUICKSTART.md)
and [deploy/gcp/README.md](deploy/gcp/README.md). Additional reference docs
(API, testing, deployment, security, licensing, etc.) live in
[docs/](docs/DOCS_INDEX.md).

## Usage Example

1. **Define Scope**: Use custom baseline builder to select controls
   - Choose workflow: Custom (build your own) or Template (use NIST baselines)
   - Select families: AC, AU, IA, etc.
   - Pick specific controls: AC-1, AC-2, AU-6, etc.
   - Choose mode: Quick/Smart/Deep

2. **Upload Evidence**: Drag & drop compliance documents
   - Policies (PDF, DOCX)
   - Screenshots (PNG, JPEG)
   - Configurations (JSON, YAML)
   - Network diagrams (images)

3. **AI Analysis**: Multi-agent system processes evidence
   - Extracts security controls
   - Maps to NIST 800-53
   - Validates compliance
   - Identifies gaps

4. **Get Results**: Download OSCAL artifacts & remediation plans
   - SSP components
   - POA&M entries  
   - Gap analysis report
   - Implementation tasks with code

## API Endpoints

- `GET /api/baselines` - NIST baseline definitions
- `GET /api/control-families` - 20 NIST control families with counts
- `GET /api/controls?family={code}` - Controls for specific family
- `GET /api/predefined-scopes` - Preconfigured assessment scopes
- `POST /api/estimate-scope` - Estimate processing for scope configuration
- `POST /api/analyze` - Upload files and start analysis
- `GET /api/status/{session_id}` - Check processing status
- `GET /api/results/{session_id}` - Retrieve analysis results
- `GET /api/results/{session_id}/oscal` - Download generated OSCAL
- `DELETE /api/sessions/{session_id}` - Clean up session data
- `WS /ws/{session_id}` - Real-time status updates

## Security Features

- **Application Login**: Server-enforced routes with signed six-hour `HttpOnly` sessions
- **Analysis Authorization**: Separate operator access key for evidence submission
- **Local DLP**: Sensitive values are redacted before evidence is sent to Gemini
- **Prompt Injection Defense**: Untrusted evidence is bounded, scanned, and isolated in prompts
- **Output Validation**: Structured model output is schema-checked and fails closed
- **Resource Controls**: Upload limits, rate limiting, session expiry, and model-call budgets
- **Human Review**: Low-confidence assessments are explicitly flagged for review
- **Deployment Security**: Runtime secrets in Google Secret Manager and restricted CORS

See [SECURITY.md](docs/SECURITY.md) for reporting guidance and [API.md](docs/API.md) for
the API security contract.

## How We Use Gemini 2.5 Pro

TRACE uses Gemini 2.5 Pro to assist with evidence extraction, control mapping,
gap analysis, OSCAL generation, validation, and remediation planning. Model
output is treated as untrusted and is validated before it becomes an assessment
artifact.

**Key Capabilities:**
- **Multi-document Correlation**: Combines policy documents, technical configs, and visual evidence to prove control implementation
- **NIST 800-53 Rev 5 Integration**: Full catalog with guidance prose for context-aware validation
- **Structured Output**: JSON schema constraints ensure valid OSCAL artifact generation
- **Batch Processing**: Smart prioritization reduces API calls by 75% for standard controls
- **Adaptive Reasoning**: Deep thinking mode for complex gaps, fast batch mode for routine validations

## License

**Dual License Model:**

- **Free for Government & Non-Profit**: Government agencies, non-profit organizations, educational institutions, and individual researchers may use TRACE freely.
- **Commercial License Required**: For-profit companies require a paid Commercial License.

See [LICENSE](LICENSE) for full terms or contact licensing@eucann.life for commercial licensing.
