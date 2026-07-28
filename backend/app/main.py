"""
TRACE FastAPI Backend - Main Application Entrypoint

Implements the compliance analysis service that processes uploaded evidence
documents through a 5-agent AI pipeline (all powered by GeminiService):
  1. Evidence Analyzer  - extract security controls/policies from documents
  2. Control Mapper      - map evidence to NIST 800-53 controls, find gaps
  3. OSCAL Generator      - produce OSCAL 1.2.0 SSP components and POA&M entries
  4. NIST Validator       - validate control implementations against NIST guidance
  5. Remediation Planner  - generate prioritized remediation recommendations

Also exposes REST endpoints for scope selection/estimation, WebSocket-based
real-time progress updates, and session-token based access control so that
results can only be retrieved by the session that created them.
"""

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, WebSocket, WebSocketDisconnect, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from typing import List, Optional, Dict
from dataclasses import dataclass, field
import uuid
import asyncio
import json
import time
import re
import logging
from datetime import datetime, timezone

from app.config import get_settings
from app.models import ProcessingStatus, AnalysisResult, AssessmentScopeRequest, ProcessingEstimate, RiskLevel
from app.utils.document_processor import DocumentProcessor
from app.services.gemini_service import GeminiService
from app.services.baseline_service import BaselineService, AssessmentScope
from app.services.nist_catalog_service import get_nist_catalog_service
from app.security.rate_limiter import RateLimiter
from app.security.audit_logger import get_audit_logger
from app.security.prompt_injection import PromptInjectionDefense

logger = logging.getLogger("trace.main")
audit = get_audit_logger()

# Valid UUID4 pattern used to reject obviously forged session IDs early
_SESSION_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)

# ============================================================================
# Processing Metrics Tracking (Task 14)
# ============================================================================

@dataclass
class ProcessingMetrics:
    """Track optimization metrics during assessment processing"""
    session_id: str
    start_time: float = field(default_factory=time.time)
    end_time: Optional[float] = None
    
    # Scope metrics
    baseline: str = "all"
    assessment_mode: str = "deep"
    controls_in_scope: int = 0
    
    # Processing metrics
    total_controls: int = 0
    controls_validated: int = 0
    controls_skipped: int = 0
    critical_controls: int = 0
    standard_controls: int = 0
    passing_controls: int = 0
    
    # API metrics
    api_calls_made: int = 0
    api_calls_batch: int = 0
    api_calls_individual: int = 0
    
    # Performance metrics
    tokens_used: int = 0
    tokens_estimated: int = 0
    cache_hit_rate: float = 0.0
    
    # Results
    gaps_found: int = 0
    critical_gaps: int = 0
    
    def finish(self):
        """Mark processing as complete and calculate duration"""
        self.end_time = time.time()
    
    def duration_seconds(self) -> float:
        """Get processing duration in seconds"""
        if self.end_time:
            return self.end_time - self.start_time
        return time.time() - self.start_time
    
    def duration_minutes(self) -> float:
        """Get processing duration in minutes"""
        return self.duration_seconds() / 60
    
    def token_efficiency(self) -> float:
        """Calculate token efficiency (actual vs estimated)"""
        if self.tokens_estimated > 0:
            return (1 - (self.tokens_used / self.tokens_estimated)) * 100
        return 0.0
    
    def to_dict(self) -> dict:
        """Convert to dictionary for logging"""
        return {
            "session_id": self.session_id,
            "duration_minutes": round(self.duration_minutes(), 2),
            "scope": {
                "baseline": self.baseline,
                "mode": self.assessment_mode,
                "controls_in_scope": self.controls_in_scope
            },
            "processing": {
                "total_controls": self.total_controls,
                "validated": self.controls_validated,
                "skipped": self.controls_skipped,
                "prioritization": {
                    "critical": self.critical_controls,
                    "standard": self.standard_controls,
                    "passing": self.passing_controls
                }
            },
            "api_usage": {
                "total_calls": self.api_calls_made,
                "batch_calls": self.api_calls_batch,
                "individual_calls": self.api_calls_individual,
                "average_controls_per_call": round(self.total_controls / self.api_calls_made, 2) if self.api_calls_made > 0 else 0
            },
            "performance": {
                "tokens_used": self.tokens_used,
                "tokens_estimated": self.tokens_estimated,
                "token_efficiency_percent": round(self.token_efficiency(), 2),
                "cache_hit_rate_percent": round(self.cache_hit_rate * 100, 2)
            },
            "results": {
                "gaps_found": self.gaps_found,
                "critical_gaps": self.critical_gaps
            }
        }

# Store metrics for each session
processing_metrics = {}

# ---------------------------------------------------------------------------
# Session registry – maps session_id -> {token, created_at, ...}
# ---------------------------------------------------------------------------
# The token is a second UUID that the caller must supply to access results,
# preventing Insecure Direct Object Reference (AG10 / AG02).
session_registry: Dict[str, Dict] = {}

def _create_session_record(session_id: str) -> str:
    """Register a new session and return its access token."""
    token = str(uuid.uuid4())
    session_registry[session_id] = {
        "token":      token,
        "created_at": time.monotonic(),
    }
    return token


def _validate_session_token(session_id: str, token: str) -> bool:
    """Return True iff the supplied token matches the session's access token."""
    record = session_registry.get(session_id)
    if not record:
        return False
    return record["token"] == token


def _validate_session_id(session_id: str) -> None:
    """Raise 400 if session_id is not a valid UUID4."""
    if not _SESSION_ID_RE.match(session_id):
        raise HTTPException(status_code=400, detail="Invalid session identifier.")


# Background task: clean up expired sessions to prevent unbounded memory growth
# (LLM10 / AG05 – Unbounded Consumption).
async def _session_cleanup_loop() -> None:
    while True:
        await asyncio.sleep(3600)  # Run every hour
        try:
            ttl = settings.session_ttl_seconds
            now = time.monotonic()
            expired = [
                sid for sid, rec in list(session_registry.items())
                if (now - rec["created_at"]) > ttl
            ]
            for sid in expired:
                session_registry.pop(sid, None)
                processing_sessions.pop(sid, None)
                analysis_results.pop(sid, None)
                processing_metrics.pop(sid, None)
            if expired:
                logger.info("Session cleanup removed %d expired sessions.", len(expired))
        except Exception:
            pass  # Never crash the cleanup loop

# ============================================================================
# FastAPI Application Setup
# ============================================================================

# Initialize FastAPI app
app = FastAPI(
    title="TRACE - Traceable Risk, Artifact & Control Evaluation",
    description="AI-Powered Compliance Automation using Google Gemini",
    version="0.1.0"
)

# Settings
settings = get_settings()

# ── Security middleware (LLM10/AG05 rate limiting) ──────────────────────────
app.add_middleware(RateLimiter, trusted_proxy_hops=settings.trusted_proxy_hops)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins.split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize services
document_processor = DocumentProcessor()
gemini_service = GeminiService()
baseline_service = BaselineService()
nist_catalog_service = get_nist_catalog_service()

# In-memory storage for demo (use Redis/DB in production)
processing_sessions = {}
analysis_results = {}


@app.on_event("startup")
async def _startup():
    asyncio.create_task(_session_cleanup_loop())


@app.get("/")
async def root():
    """Health check endpoint"""
    return {
        "service": "TRACE - Traceable Risk, Artifact & Control Evaluation",
        "status": "operational",
        "version": "0.1.0",
        "powered_by": "Google Gemini"
    }


@app.get("/health")
async def health_check():
    """Detailed health check"""
    return {
        "status": "healthy",
        "timestamp": datetime.utcnow().isoformat(),
        "services": {
            "api": "operational",
            "gemini": "operational"
        }
    }


# ============================================================================
# Baseline and Scope Selection API Endpoints
# ============================================================================

@app.get("/api/baselines")
async def get_baselines():
    """
    Get available NIST 800-53 baselines
    
    Returns baseline definitions with control counts:
    - low: 53 controls (minimum recommended baseline)
    - moderate: 325 controls (most common for federal systems)
    - high: 421 controls (high impact systems)
    - custom: User-defined control selection
    - all: All 1,191 controls from NIST 800-53 Rev 5
    """
    try:
        baselines = {
            "low": {
                "name": "Low Baseline",
                "description": "Minimum baseline for low-impact systems",
                "control_count": 53,
                "families_included": ["AC", "AT", "AU", "CA", "CM", "CP", "IA", "IR", "MA", "MP", "PE", "PL", "PS", "SA", "SC", "SI"],
                "recommended_for": "Low-impact systems, development environments, internal tools"
            },
            "moderate": {
                "name": "Moderate Baseline",
                "description": "Standard baseline for moderate-impact systems (Low + enhancements)",
                "control_count": 325,
                "families_included": ["AC", "AT", "AU", "CA", "CM", "CP", "IA", "IR", "MA", "MP", "PE", "PL", "PS", "RA", "SA", "SC", "SI", "SR"],
                "recommended_for": "Most federal systems, financial services, healthcare applications"
            },
            "high": {
                "name": "High Baseline",
                "description": "Comprehensive baseline for high-impact systems (Moderate + enhancements)",
                "control_count": 421,
                "families_included": ["AC", "AT", "AU", "CA", "CM", "CP", "IA", "IR", "MA", "MP", "PE", "PL", "PS", "RA", "SA", "SC", "SI", "SR"],
                "recommended_for": "High-impact systems, national security systems, critical infrastructure"
            },
            "custom": {
                "name": "Custom Selection",
                "description": "User-defined control selection",
                "control_count": 0,
                "families_included": [],
                "recommended_for": "Specific compliance requirements, targeted assessments, control subset validation"
            },
            "all": {
                "name": "All Controls",
                "description": "Complete NIST 800-53 Rev 5 catalog",
                "control_count": 1191,
                "families_included": ["AC", "AT", "AU", "CA", "CM", "CP", "IA", "IR", "MA", "MP", "PE", "PL", "PM", "PS", "PT", "RA", "SA", "SC", "SI", "SR"],
                "recommended_for": "Comprehensive assessments, full catalog validation, research purposes"
            }
        }
        return baselines
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/control-families")
async def get_control_families():
    """
    Get all NIST 800-53 control families with metadata
    
    Returns family codes, names, and control counts for filtering
    """
    try:
        families = baseline_service.get_control_families()
        return {"families": families}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/controls")
async def get_controls(family: Optional[str] = None):
    """
    Get controls, optionally filtered by family
    
    Args:
        family: Optional family code (e.g., 'AC', 'AU') to filter controls
    
    Returns:
        List of controls with id and title
    """
    try:
        nist_service = get_nist_catalog_service()
        
        if family:
            controls = nist_service.get_controls_by_family(family)
        else:
            all_controls = nist_service.get_all_controls()
            controls = [{"id": c.id, "title": c.title, "family_code": c.family} for c in all_controls]
        
        return {"controls": controls}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/predefined-scopes")
async def get_predefined_scopes():
    """
    Get predefined assessment scopes
    
    Returns common control groupings:
    - cloud_security: AC, IA, SC, AU, CM (cloud infrastructure focus)
    - identity_access: AC, IA, AU (identity and access management)
    - audit_logging: AU, SI, IR (audit and monitoring)
    - data_protection: SC, MP, PE (data security and privacy)
    - incident_response: IR, CP, AU (incident handling)
    - technical_only: All technical families excluding policy/procedure
    """
    try:
        scopes = baseline_service.get_predefined_scopes()
        return {"scopes": scopes}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/estimate-scope")
async def estimate_scope(scope_request: AssessmentScopeRequest):
    """
    Estimate processing requirements for a given scope
    
    Accepts: AssessmentScopeRequest with baseline, control families, mode
    Returns: ProcessingEstimate with control count, tokens, time, cost
    
    Assessment modes:
    - quick: Batch validation (200 tokens/control, ~1 sec/control)
    - smart: Selective deep reasoning (1000 tokens/control, ~2 sec/control)
    - deep: Full reasoning for all (8000 tokens/control, ~5 sec/control)
    """
    try:
        # Validate scope configuration
        # Treat empty array as "all families" (same as None)
        if scope_request.control_families is not None and len(scope_request.control_families) == 0:
            scope_request.control_families = None
        
        if scope_request.control_families is not None:
            # Validate family codes
            valid_families = {"AC", "AT", "AU", "CA", "CM", "CP", "IA", "IR", "MA", "MP", 
                            "PE", "PL", "PM", "PS", "PT", "RA", "SA", "SC", "SI", "SR"}
            invalid_families = set(scope_request.control_families) - valid_families
            if invalid_families:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid control families: {', '.join(invalid_families)}. Valid families are: {', '.join(sorted(valid_families))}"
                )
        
        # Get all control IDs from catalog
        all_control_ids = nist_catalog_service.get_all_control_ids()
        
        # Create AssessmentScope object
        scope = AssessmentScope(
            baseline=scope_request.baseline,
            control_families=scope_request.control_families,
            specific_controls=scope_request.specific_controls,
            mode=scope_request.mode
        )
        
        # Filter controls based on scope
        filtered_controls = baseline_service.filter_controls(
            all_control_ids=all_control_ids,
            scope=scope
        )
        
        # Validate that filtering resulted in at least some controls
        if len(filtered_controls) == 0:
            raise HTTPException(
                status_code=400,
                detail="The specified scope resulted in zero controls. Please adjust your baseline, families, or specific controls selection."
            )
        
        # Calculate estimate (pass count, not list)
        estimate = baseline_service.estimate_processing(
            control_count=len(filtered_controls),
            mode=scope_request.mode
        )
        
        return estimate
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# Document Processing Endpoints
# ============================================================================


@app.post("/api/analyze")
async def analyze_documents(
    request: Request,
    files: List[UploadFile] = File(...),
    scope_json: Optional[str] = Form(None)
):
    """
    Upload and analyze compliance evidence documents with optional scope filtering.

    Returns a session_id **and** a session_token.  The token must be supplied as
    the ``X-Session-Token`` header on all subsequent requests for this session.
    """
    try:
        expected_key = settings.analysis_api_key
        if settings.environment == "production" or expected_key:
            import secrets

            provided_key = request.headers.get("x-analysis-key", "")
            if not expected_key:
                raise HTTPException(
                    status_code=503,
                    detail="Analysis authentication is not configured.",
                )
            if not secrets.compare_digest(provided_key, expected_key):
                raise HTTPException(status_code=401, detail="Invalid analysis access key.")

        # Validate file uploads
        if not files or len(files) == 0:
            raise HTTPException(status_code=400, detail="No files provided")

        if len(files) > 20:
            raise HTTPException(status_code=400, detail="Maximum 20 files allowed per upload")

        # Validate and read files with per-file and aggregate request bounds.
        file_data = []
        total_upload_bytes = 0
        for file in files:
            # ── Input hardening (AG03 / LLM04) ───────────────────────────
            # Sanitize filename – strip path traversal and dangerous chars
            safe_filename = PromptInjectionDefense.wrap_filename(file.filename or "unknown")

            if file.content_type not in settings.allowed_file_types:
                raise HTTPException(
                    status_code=415,
                    detail="Unsupported file type. Supported types: PDF, DOCX, PNG, JPEG, JSON, YAML, TXT"
                )

            if (
                file.content_type.startswith("image/")
                and not settings.allow_external_image_processing
            ):
                raise HTTPException(
                    status_code=415,
                    detail=(
                        "Image analysis is disabled because raw images cannot be DLP-redacted "
                        "before external model processing."
                    ),
                )

            content = bytearray()
            while chunk := await file.read(1024 * 1024):
                content.extend(chunk)
                total_upload_bytes += len(chunk)
                if len(content) > settings.max_upload_size:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds maximum allowed size of {settings.max_upload_size // (1024*1024)}MB"
                    )
                if total_upload_bytes > settings.max_total_upload_size:
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            "Combined upload exceeds the maximum allowed size of "
                            f"{settings.max_total_upload_size // (1024*1024)}MB"
                        ),
                    )

            file_content = bytes(content)

            file_data.append({
                'content':      file_content,
                'filename':     safe_filename,
                'content_type': file.content_type,
            })

        # Parse scope configuration if provided
        scope_request = None
        if scope_json:
            try:
                scope_data = json.loads(scope_json)
                scope_request = AssessmentScopeRequest(**scope_data)
            except Exception:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid scope configuration. Please check the format and try again."
                )

        # Create new session
        session_id = str(uuid.uuid4())
        session_token = _create_session_record(session_id)

        # Initialize session status BEFORE starting background task
        status = ProcessingStatus(
            session_id=session_id,
            stage="initializing",
            progress=1,
            current_step="Initializing",
            message="Starting AI agent processing pipeline..."
        )
        processing_sessions[session_id] = status

        # Audit log (AG06)
        client_ip = None
        for f_info in file_data:
            audit.file_upload(session_id, f_info['filename'], len(f_info['content']), f_info['content_type'])
        audit.session_created(session_id, len(file_data), ip=client_ip)

        # Process files in background with scope filtering
        asyncio.create_task(process_documents_async(session_id, file_data, scope_request))

        return {
            "session_id":    session_id,
            "session_token": session_token,
            "status":        "processing",
            "message":       f"Processing {len(file_data)} files",
            "files_received": len(file_data),
            "scope_applied": scope_request is not None,
        }

    except HTTPException:
        raise
    except Exception:
        logger.exception("Unexpected error in /api/analyze")
        raise HTTPException(status_code=500, detail="An internal error occurred. Please try again.")


async def process_documents_async(
    session_id: str, 
    file_data: List[Dict[str, any]],
    scope_request: Optional[AssessmentScopeRequest] = None
):
    """
    Background task: run the full 5-agent compliance analysis pipeline for one
    session (evidence analysis -> control mapping -> OSCAL generation ->
    NIST validation -> remediation planning), writing progress to
    `processing_sessions[session_id]` and the final result to
    `analysis_results[session_id]`.

    If `scope_request` is provided, only the selected baseline/control
    families/mode are processed (see Step 0 below), which reduces the number
    of Gemini calls and tokens used.
    """
    # Immediately update status to show we've started
    update_status(session_id, "initializing", 1, "Initializing AI agents and processing pipeline...")
    
    # Initialize metrics tracking
    metrics = ProcessingMetrics(session_id=session_id)
    processing_metrics[session_id] = metrics
    call_budget = gemini_service.begin_call_budget(settings.max_gemini_calls_per_session)
    
    try:
        # Step 0: Apply scope filtering if provided
        filtered_control_ids = None
        assessment_mode = "deep"  # default mode
        
        if scope_request:
            update_status(session_id, "scoping", 5, "Applying assessment scope filters")
            
            # Get all control IDs from catalog
            all_control_ids = nist_catalog_service.get_all_control_ids()
            
            # Create AssessmentScope object
            scope = AssessmentScope(
                baseline=scope_request.baseline,
                control_families=scope_request.control_families,
                specific_controls=scope_request.specific_controls,
                mode=scope_request.mode
            )
            
            # Filter controls based on scope configuration
            filtered_control_ids = baseline_service.filter_controls(
                all_control_ids=all_control_ids,
                scope=scope
            )
            
            assessment_mode = scope_request.mode.value if scope_request.mode else "deep"
            
            # Track scope metrics
            metrics.baseline = scope_request.baseline.value if scope_request.baseline else "all"
            metrics.assessment_mode = assessment_mode
            metrics.controls_in_scope = len(filtered_control_ids) if filtered_control_ids else 0
            
            # Get estimate for token tracking
            estimate = baseline_service.estimate_processing(
                control_count=len(filtered_control_ids),
                mode=assessment_mode
            )
            metrics.tokens_estimated = estimate["estimated_tokens"]
            
            update_status(
                session_id, 
                "scoping", 
                8, 
                f"Scope applied: {len(filtered_control_ids)} controls, {assessment_mode} mode"
            )
        
        # Update status: Processing documents
        update_status(session_id, "processing", 10, "Processing uploaded documents")
        
        # Step 1: Process all uploaded files with progress updates
        processed_files = []
        total_files = len(file_data)
        for idx, file_info in enumerate(file_data):
            # Update progress for each file
            file_progress = 10 + int((idx / total_files) * 8)  # Progress from 10% to 18%
            update_status(session_id, "processing", file_progress, f"Processing file {idx+1}/{total_files}: {file_info['filename']}")
            
            result = document_processor.process_file(
                file_info['content'], 
                file_info['filename'],
                file_info['content_type']
            )
            result['filename'] = file_info['filename']
            processed_files.append(result)
        
        update_status(session_id, "analyzing", 20, "Agent 1: Analyzing evidence with Gemini...")
        
        # Step 2: Agent 1 - Evidence Analysis
        logger.info("[%s] Calling Gemini API: analyze_evidence with %d files", session_id, len(processed_files))
        update_status(session_id, "analyzing", 25, "Agent 1: AI extracting security controls and policies...")
        evidence_artifacts = await gemini_service.analyze_evidence(processed_files)
        logger.info("[%s] Gemini response: %d evidence artifacts created", session_id, len(evidence_artifacts))
        update_status(session_id, "analyzing", 30, f"Agent 1: Completed - {len(evidence_artifacts)} evidence artifacts identified")
        
        update_status(session_id, "mapping", 35, "Agent 2: Mapping controls to NIST 800-53...")
        
        # Step 3: Agent 2 - Control Mapping & Gap Analysis
        # If scope filtering is active, only map controls in scope
        logger.info("[%s] Calling Gemini API: map_controls_and_gaps with %d artifacts", session_id, len(evidence_artifacts))
        update_status(session_id, "mapping", 38, "Agent 2: AI analyzing control implementations...")
        control_mappings, control_gaps = await gemini_service.map_controls_and_gaps(
            evidence_artifacts,
            control_filter=filtered_control_ids  # Pass filtered controls
        )
        logger.info("[%s] Gemini response: %d mappings, %d gaps", session_id, len(control_mappings), len(control_gaps))
        update_status(session_id, "mapping", 45, f"Agent 2: Completed - {len(control_mappings)} controls mapped, {len(control_gaps)} gaps identified")
        
        # Track metrics
        metrics.total_controls = len(control_mappings)
        metrics.gaps_found = len(control_gaps)
        metrics.critical_gaps = sum(1 for g in control_gaps if g.risk_level in [RiskLevel.HIGH, RiskLevel.CRITICAL])
        
        update_status(session_id, "generating", 50, "Agent 3: Generating OSCAL 1.2.0 artifacts...")
        
        # Step 4: Agent 3 - OSCAL Generation
        logger.info("[%s] Calling Gemini API: generate_oscal_artifacts", session_id)
        update_status(session_id, "generating", 53, "Agent 3: AI creating System Security Plan components...")
        oscal_components, poam_entries = await gemini_service.generate_oscal_artifacts(
            control_mappings,
            control_gaps,
            evidence_artifacts
        )
        logger.info("[%s] Gemini response: %d components, %d POA&M entries", session_id, len(oscal_components), len(poam_entries))
        update_status(session_id, "generating", 60, f"Agent 3: Completed - {len(oscal_components)} SSP components, {len(poam_entries)} POA&M entries")
        
        update_status(session_id, "validating_nist", 65, "Agent 4: Validating against NIST 800-53 Rev 5...")
        
        # Step 5: Agent 4 - NIST Validation with mode-specific optimization
        if assessment_mode == "quick":
            # Quick mode: Use batch validation for all controls
            update_status(session_id, "validating_nist", 65, "Quick validation: Batch processing controls")
            control_ids = [m.control_id for m in control_mappings]
            nist_validation_results = await gemini_service.validate_controls_batch(
                control_ids,
                evidence_artifacts,
                batch_size=settings.batch_validation_size
            )
            metrics.controls_validated = len(control_ids)
            metrics.api_calls_batch = len(control_ids) // settings.batch_validation_size + 1
            metrics.api_calls_made = metrics.api_calls_batch
            
        elif assessment_mode == "smart":
            # Smart mode: Prioritize and use selective validation
            update_status(session_id, "validating_nist", 65, "Smart validation: Prioritizing controls")
            prioritized = gemini_service.prioritize_controls(control_mappings, control_gaps)
            
            # Track prioritization
            metrics.critical_controls = len(prioritized["critical"])
            metrics.standard_controls = len(prioritized["standard"])
            metrics.passing_controls = len(prioritized["passing"])
            
            # Batch validate standard controls
            standard_results = []
            if prioritized["standard"]:
                standard_results = await gemini_service.validate_controls_batch(
                    prioritized["standard"],
                    evidence_artifacts,
                    batch_size=settings.batch_validation_size
                )
                metrics.api_calls_batch += len(prioritized["standard"]) // settings.batch_validation_size + 1
            
            # Deep validate critical controls concurrently
            critical_results = []
            if prioritized["critical"]:
                mapping_lookup = {m.control_id: m for m in control_mappings}
                critical_coroutines = [
                    gemini_service.validate_against_nist_requirements(
                        [mapping_lookup[cid]],
                        evidence_artifacts
                    )
                    for cid in prioritized["critical"]
                    if cid in mapping_lookup
                ]
                gathered = await asyncio.gather(*critical_coroutines)
                for result_list in gathered:
                    critical_results.extend(result_list)
                    metrics.api_calls_individual += 1
            
            # Skip passing controls if configured
            passing_results = []
            if not settings.skip_passing_controls and prioritized["passing"]:
                passing_results = await gemini_service.validate_controls_batch(
                    prioritized["passing"],
                    evidence_artifacts,
                    batch_size=settings.batch_validation_size
                )
                metrics.api_calls_batch += len(prioritized["passing"]) // settings.batch_validation_size + 1
            else:
                metrics.controls_skipped = len(prioritized["passing"])
            
            metrics.controls_validated = len(prioritized["critical"]) + len(prioritized["standard"]) + len(passing_results)
            metrics.api_calls_made = metrics.api_calls_batch + metrics.api_calls_individual
            
            nist_validation_results = standard_results + critical_results + passing_results
        else:
            # Deep mode: Full validation for all (existing behavior)
            nist_validation_results = await gemini_service.validate_against_nist_requirements(
                control_mappings,
                evidence_artifacts
            )
            metrics.controls_validated = len(control_mappings)
            metrics.api_calls_individual = len(control_mappings)
            metrics.api_calls_made = metrics.api_calls_individual
        
        update_status(session_id, "validating_oscal", 75, "Validating OSCAL artifacts with OSCAL-CLI")
        
        # Step 6: OSCAL Validation
        oscal_validation_result = await gemini_service.validate_oscal_artifacts(
            oscal_components,
            poam_entries
        )
        
        update_status(session_id, "planning", 85, "Agent 5: Generating remediation recommendations...")
        
        # Step 7: Agent 5 - Remediation Planning with mode-specific optimization
        if assessment_mode == "quick":
            # Quick mode: Use lightweight batch remediation
            update_status(session_id, "planning", 87, "Quick mode: AI generating concise recommendations...")
            remediation_tasks = await gemini_service._batch_remediation(
                control_gaps,
                evidence_artifacts,
                batch_size=settings.batch_remediation_size
            )
        elif assessment_mode == "smart":
            # Smart mode: Deep reasoning only for high/critical gaps
            update_status(session_id, "planning", 87, "Smart mode: AI prioritizing critical gaps...")
            
            # Separate high/critical gaps from others
            critical_gaps = [g for g in control_gaps if g.risk_level in settings.deep_reasoning_risk_levels]
            standard_gaps = [g for g in control_gaps if g.risk_level not in settings.deep_reasoning_risk_levels]
            
            # Deep reasoning for critical gaps
            critical_tasks = []
            if critical_gaps:
                update_status(session_id, "planning", 88, f"Smart mode: Deep reasoning for {len(critical_gaps)} critical gaps...")
                critical_tasks = await gemini_service.generate_recommendations_with_reasoning(
                    critical_gaps,
                    nist_validation_results,
                    evidence_artifacts
                )
            
            # Batch remediation for standard gaps
            standard_tasks = []
            if standard_gaps:
                standard_tasks = await gemini_service._batch_remediation(
                    standard_gaps,
                    evidence_artifacts,
                    batch_size=settings.batch_remediation_size
                )
            
            remediation_tasks = critical_tasks + standard_tasks
        else:
            # Deep mode: Full reasoning for all (existing behavior)
            update_status(session_id, "planning", 87, f"Deep mode: AI generating detailed recommendations for {len(control_gaps)} gaps...")
            remediation_tasks = await gemini_service.generate_recommendations_with_reasoning(
                control_gaps,
                nist_validation_results,
                evidence_artifacts
            )
        
        update_status(session_id, "finalizing", 93, f"Finalizing {len(remediation_tasks)} remediation tasks...")

        # Build assessment scope metadata if filtering was applied
        assessment_scope = None
        if scope_request:
            assessment_scope = {
                "baseline": scope_request.baseline.value if scope_request.baseline else "all",
                "control_families": scope_request.control_families or [],
                "mode": assessment_mode,
                "controls_in_scope": len(filtered_control_ids) if filtered_control_ids else len(control_mappings),
                "controls_processed": len(control_mappings),
                "predefined_scope": scope_request.predefined_scope
            }

        compliance_score = calculate_compliance_score(control_mappings, control_gaps)
        n_critical = sum(1 for g in control_gaps if g.risk_level == "critical")

        # ── Human oversight flags (LLM06 / AG04) ─────────────────────────
        requires_human_review = False
        review_reasons: list[str] = []

        if compliance_score < settings.low_confidence_score_threshold:
            requires_human_review = True
            review_reasons.append(
                f"Overall compliance score ({compliance_score:.1f}%) is below the "
                f"review threshold ({settings.low_confidence_score_threshold:.1f}%). "
                "Results may be incomplete – manual verification is strongly recommended."
            )
        if n_critical > 0:
            requires_human_review = True
            review_reasons.append(
                f"{n_critical} critical gap(s) identified. These require immediate human review "
                "before relying on AI-generated remediation guidance."
            )
        if len(evidence_artifacts) == 0:
            requires_human_review = True
            review_reasons.append("No evidence artifacts were extracted. Results are based on minimal evidence.")
        if len(control_mappings) == 0:
            requires_human_review = True
            review_reasons.append(
                "No control mappings passed structured output validation. Do not treat this assessment as complete."
            )
        if len(nist_validation_results) < len(control_mappings):
            requires_human_review = True
            review_reasons.append(
                f"Only {len(nist_validation_results)} of {len(control_mappings)} mapped controls completed NIST validation."
            )
        if call_budget.exhausted:
            requires_human_review = True
            review_reasons.append(
                f"The analysis reached its {call_budget.limit}-call model budget and may be incomplete."
            )
        if not oscal_validation_result.is_valid:
            requires_human_review = True
            review_reasons.append(
                "OSCAL schema validation did not pass. Review validation messages before exporting artifacts."
            )
        if any(task.code_snippets for task in remediation_tasks):
            requires_human_review = True
            review_reasons.append(
                "Remediation includes AI-generated code or configuration. Review and test it before execution."
            )

        if requires_human_review:
            audit.low_confidence_warning(session_id, compliance_score, n_critical)

        # Create final analysis result with all validation data
        result = AnalysisResult(
            session_id=session_id,
            evidence_artifacts=evidence_artifacts,
            control_mappings=control_mappings,
            control_gaps=control_gaps,
            oscal_components=oscal_components,
            poam_entries=poam_entries,
            nist_validation_results=nist_validation_results,
            oscal_validation_result=oscal_validation_result,
            remediation_tasks=remediation_tasks,
            total_controls_analyzed=len(control_mappings),
            implemented_controls=sum(1 for m in control_mappings if m.implementation_status == "implemented"),
            gaps_identified=len(control_gaps),
            critical_gaps=n_critical,
            overall_compliance_score=compliance_score,
            assessment_scope=assessment_scope,
            requires_human_review=requires_human_review,
            human_review_reasons=review_reasons,
        )

        # Store result
        analysis_results[session_id] = result

        # Finalize metrics and log (use logger, not print)
        metrics.api_calls_made = call_budget.used
        metrics.finish()
        logger.info(
            "Processing complete for session %s: %s",
            session_id,
            json.dumps(metrics.to_dict()),
        )

        update_status(session_id, "complete", 100, "Analysis complete with NIST & OSCAL validation!")

    except Exception as e:
        # Log full details server-side; return only a generic message to the client
        # (LLM02 – Sensitive Information Disclosure)
        audit.processing_error(session_id, "unknown", type(e).__name__)
        logger.exception("Unhandled error during processing for session %s", session_id)

        if session_id in processing_metrics:
            processing_metrics[session_id].finish()

        update_status(session_id, "error", 0, "Processing failed. Please try again.", error="An internal error occurred.")


def update_status(session_id: str, stage: str, progress: int, message: str, error: str = None):
    """
    Record the current stage/progress/message for a session so that HTTP
    polling (`/api/status/{session_id}`) and the WebSocket endpoint can report
    real-time progress back to the client.
    """
    status = ProcessingStatus(
        session_id=session_id,
        stage=stage,
        progress=progress,
        current_step=stage.capitalize(),
        message=message,
        error=error
    )
    processing_sessions[session_id] = status


def calculate_compliance_score(mappings: List, gaps: List) -> float:
    """
    Compute an overall compliance score as a percentage:
    implemented controls / (all mapped controls + gaps) * 100.
    Returns 0.0 when there are no mappings or the denominator is 0.
    """
    if not mappings:
        return 0.0

    implemented = sum(1 for m in mappings if m.implementation_status == "implemented")
    total = len(mappings) + len(gaps)

    if total == 0:
        return 0.0

    score = (implemented / total) * 100
    return round(score, 2)


def _require_session_token(session_id: str, token: str | None) -> None:
    """
    Enforce session ownership (AG02 / AG10 – Insufficient Authorization /
    Insecure Direct Object Reference).

    Raises HTTP 401 if the token is missing or incorrect.
    """
    _validate_session_id(session_id)
    if not token or not _validate_session_token(session_id, token):
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid session token. Include your session_token in the X-Session-Token header."
        )


@app.get("/api/status/{session_id}")
async def get_status(session_id: str, request: Request):
    """Get processing status for a session (requires X-Session-Token header)"""
    token = request.headers.get("x-session-token")
    _require_session_token(session_id, token)
    audit.session_accessed(session_id, "/api/status")

    if session_id not in processing_sessions:
        raise HTTPException(status_code=404, detail="Session not found")

    return processing_sessions[session_id]


@app.get("/api/results/{session_id}")
async def get_results(session_id: str, request: Request):
    """Get analysis results for a completed session (requires X-Session-Token header)"""
    token = request.headers.get("x-session-token")
    _require_session_token(session_id, token)
    audit.session_accessed(session_id, "/api/results")

    if session_id not in analysis_results:
        if session_id in processing_sessions:
            status = processing_sessions[session_id]
            if status.stage != "complete":
                raise HTTPException(
                    status_code=202,
                    detail=f"Analysis still in progress: {status.stage}"
                )
        raise HTTPException(status_code=404, detail="Results not found")

    return analysis_results[session_id]


@app.delete("/api/sessions/{session_id}")
async def delete_session(session_id: str, request: Request):
    """
    Clean up session data to prevent memory leaks (requires X-Session-Token header).
    """
    token = request.headers.get("x-session-token")
    _require_session_token(session_id, token)

    deleted = []

    if session_id in processing_sessions:
        del processing_sessions[session_id]
        deleted.append("processing_status")

    if session_id in processing_metrics:
        del processing_metrics[session_id]
        deleted.append("metrics")

    if session_id in analysis_results:
        del analysis_results[session_id]
        deleted.append("results")

    session_registry.pop(session_id, None)

    if not deleted:
        raise HTTPException(status_code=404, detail="Session not found")

    return {
        "session_id": session_id,
        "deleted":    deleted,
        "message":    "Session cleaned up successfully.",
    }


@app.get("/api/results/{session_id}/oscal")
async def download_oscal(session_id: str, request: Request):
    """Download OSCAL artifacts as JSON (requires X-Session-Token header)"""
    token = request.headers.get("x-session-token")
    _require_session_token(session_id, token)

    if session_id not in analysis_results:
        raise HTTPException(status_code=404, detail="Results not found")

    result = analysis_results[session_id]

    oscal_output = {
        "system-security-plan": {
            "metadata": {
                "title": "TRACE Generated SSP",
                "last-modified": datetime.now(timezone.utc).isoformat(),
                "version": "1.0.0",
                "oscal-version": "1.2.0"
            },
            "components": [c.dict() for c in result.oscal_components]
        },
        "plan-of-action-and-milestones": {
            "metadata": {
                "title": "TRACE Generated POA&M",
                "last-modified": datetime.now(timezone.utc).isoformat(),
                "version": "1.0.0",
                "oscal-version": "1.2.0"
            },
            "poam-items": [p.dict() for p in result.poam_entries]
        }
    }

    return JSONResponse(content=oscal_output)


@app.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    """
    Push real-time processing status to the client for a session
    (connect with `?token=<session_token>`; closes with 4001 if the token is
    missing/invalid, or 4004 if the session doesn't exist).
    """
    _validate_session_id(session_id)

    # Token must be passed as a query param for WebSocket (headers not standard)
    token = websocket.query_params.get("token")
    if not token or not _validate_session_token(session_id, token):
        await websocket.close(code=4001, reason="Unauthorized: invalid or missing session token")
        return

    if session_id not in processing_sessions:
        await websocket.close(code=4004, reason="Session not found")
        return
    
    await websocket.accept()
    
    try:
        last_stage = None
        last_progress = None
        while True:
            if session_id in processing_sessions:
                status = processing_sessions[session_id]
                # Only push when something actually changed
                if status.stage != last_stage or status.progress != last_progress:
                    await websocket.send_json(status.dict())
                    last_stage = status.stage
                    last_progress = status.progress
                
                if status.stage in ["complete", "error"]:
                    break
            
            await asyncio.sleep(1)  # Poll every second
            
    except WebSocketDisconnect:
        # Client closed the connection (e.g. navigated away); nothing to clean up beyond logging.
        logger.info("WebSocket disconnected for session %s", session_id)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
