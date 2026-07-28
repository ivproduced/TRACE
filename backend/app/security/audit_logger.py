"""
Structured Audit Logger (AG06)

Provides a security-aware logger that emits structured JSON events for:
- File uploads (size, type, session)
- Session creation / access
- LLM API calls and responses
- Rate-limit violations
- Prompt injection detections
- Output validation failures
- Errors (sanitised – no raw exception messages exposed to clients)

Usage:
    logger = get_audit_logger()
    logger.upload(session_id="abc", filename="policy.pdf", size_bytes=12345)
"""

import json
import logging
import logging.handlers
import os
import time
from typing import Any, Dict, Optional


# ---------------------------------------------------------------------------
# Module-level logging setup
# ---------------------------------------------------------------------------

_LOG_DIR  = os.environ.get("TRACE_LOG_DIR", "/tmp/trace/logs")
_LOG_FILE = os.path.join(_LOG_DIR, "security_audit.jsonl")

def _setup_logging() -> None:
    """Configure the "trace" logger once: console output plus a rotating JSON-lines audit file."""
    os.makedirs(_LOG_DIR, exist_ok=True)

    root = logging.getLogger("trace")
    if root.handlers:
        return  # Already configured

    root.setLevel(logging.INFO)

    # Console handler
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    root.addHandler(ch)

    # Rotating file handler for security audit trail
    try:
        fh = logging.handlers.RotatingFileHandler(
            _LOG_FILE,
            maxBytes=10 * 1024 * 1024,  # 10 MB
            backupCount=5,
            encoding="utf-8",
        )
        fh.setLevel(logging.INFO)
        fh.setFormatter(logging.Formatter("%(message)s"))  # Raw JSON lines
        root.addHandler(fh)
    except OSError:
        pass  # File system may not be writable in all environments


_setup_logging()


class AuditLogger:
    """Structured JSON event logger for security-relevant actions."""

    def __init__(self) -> None:
        self._log = logging.getLogger("trace.audit")

    # ------------------------------------------------------------------
    # Internal emit
    # ------------------------------------------------------------------

    def _emit(self, event_type: str, data: Dict[str, Any]) -> None:
        record: Dict[str, Any] = {
            "ts":    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "event": event_type,
            **data,
        }
        self._log.info(json.dumps(record, default=str))

    # ------------------------------------------------------------------
    # Public event helpers
    # ------------------------------------------------------------------

    def session_created(self, session_id: str, file_count: int, ip: Optional[str] = None) -> None:
        """Log that a new analysis session was created."""
        self._emit("session_created", {
            "session_id": session_id,
            "file_count": file_count,
            "client_ip":  ip,
        })

    def session_accessed(self, session_id: str, endpoint: str, ip: Optional[str] = None) -> None:
        """Log that an existing session's results/status were accessed."""
        self._emit("session_accessed", {
            "session_id": session_id,
            "endpoint":   endpoint,
            "client_ip":  ip,
        })

    def file_upload(
        self,
        session_id: str,
        filename: str,
        size_bytes: int,
        content_type: str,
    ) -> None:
        """Log metadata about an uploaded evidence file (never the file contents)."""
        self._emit("file_upload", {
            "session_id":   session_id,
            "filename":     filename,
            "size_bytes":   size_bytes,
            "content_type": content_type,
        })

    def llm_call(
        self,
        session_id: str,
        agent: str,
        prompt_len: int,
        response_len: Optional[int] = None,
        error: Optional[str] = None,
    ) -> None:
        """Log a Gemini API call: which agent made it and prompt/response sizes (not contents)."""
        self._emit("llm_call", {
            "session_id":   session_id,
            "agent":        agent,
            "prompt_chars": prompt_len,
            "response_chars": response_len,
            "error":        error,
        })

    def prompt_injection_detected(
        self,
        session_id: str,
        field: str,
        filename: Optional[str] = None,
    ) -> None:
        """Log that PromptInjectionDefense flagged suspicious content in a given field/file."""
        self._emit("prompt_injection_detected", {
            "session_id": session_id,
            "field":      field,
            "filename":   filename,
        })

    def dlp_redaction(
        self,
        session_id: str,
        filename: str,
        findings: Dict[str, int],
    ) -> None:
        """Record DLP categories and counts without logging matched values."""
        self._emit("dlp_redaction", {
            "session_id": session_id,
            "filename": filename,
            "findings": findings,
            "redaction_count": sum(findings.values()),
        })

    def output_validation_failure(
        self,
        session_id: str,
        agent: str,
        detail: str,
    ) -> None:
        """Log that an LLM-produced field failed output validation, for later review."""
        self._emit("output_validation_failure", {
            "session_id": session_id,
            "agent":      agent,
            "detail":     detail,
        })

    def rate_limit_exceeded(self, ip: str, path: str) -> None:
        """Log that a client IP was throttled for exceeding the rate limit on a route."""
        self._emit("rate_limit_exceeded", {"client_ip": ip, "path": path})

    def processing_error(
        self,
        session_id: str,
        stage: str,
        error_class: str,
    ) -> None:
        """Log an error by class name only (never the full message to avoid data leaks)."""
        self._emit("processing_error", {
            "session_id":  session_id,
            "stage":       stage,
            "error_class": error_class,
        })

    def low_confidence_warning(
        self,
        session_id: str,
        overall_score: float,
        critical_gaps: int,
    ) -> None:
        """Log that a session's overall compliance score is low or has critical gaps, flagging it for human review."""
        self._emit("low_confidence_warning", {
            "session_id":    session_id,
            "overall_score": overall_score,
            "critical_gaps": critical_gaps,
        })


_instance: Optional[AuditLogger] = None


def get_audit_logger() -> AuditLogger:
    """Return the process-wide singleton AuditLogger instance."""
    global _instance
    if _instance is None:
        _instance = AuditLogger()
    return _instance
