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
        self._emit("session_created", {
            "session_id": session_id,
            "file_count": file_count,
            "client_ip":  ip,
        })

    def session_accessed(self, session_id: str, endpoint: str, ip: Optional[str] = None) -> None:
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
        self._emit("prompt_injection_detected", {
            "session_id": session_id,
            "field":      field,
            "filename":   filename,
        })

    def output_validation_failure(
        self,
        session_id: str,
        agent: str,
        detail: str,
    ) -> None:
        self._emit("output_validation_failure", {
            "session_id": session_id,
            "agent":      agent,
            "detail":     detail,
        })

    def rate_limit_exceeded(self, ip: str, path: str) -> None:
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
        self._emit("low_confidence_warning", {
            "session_id":    session_id,
            "overall_score": overall_score,
            "critical_gaps": critical_gaps,
        })


_instance: Optional[AuditLogger] = None


def get_audit_logger() -> AuditLogger:
    global _instance
    if _instance is None:
        _instance = AuditLogger()
    return _instance
