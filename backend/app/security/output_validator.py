"""
LLM Output Validator (LLM05 / AG07)

Validates and sanitises all content returned by the LLM before it is stored
or sent to clients.  Guards against:
- Overly long strings that could indicate prompt leakage or injection echoes
- Invalid control IDs injected by a compromised model response
- Malicious / executable content in code snippets
- Out-of-range numeric values (scores, risk levels)
"""

import re
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger("trace.security.output_validator")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# NIST 800-53 control ID pattern (e.g. AC-2, AC-2(1), SI-12)
_CONTROL_ID_RE = re.compile(r"^[A-Z]{2,3}-\d+(\(\d+\))?$")

_VALID_IMPLEMENTATION_STATUSES = {
    "implemented",
    "partially_implemented",
    "not_implemented",
    "planned",
}

_VALID_RISK_LEVELS = {"critical", "high", "medium", "low", "informational"}

# Field-length caps (characters).  Anything longer is trimmed.
_FIELD_LIMITS: Dict[str, int] = {
    "summary":                  2000,
    "description":              3000,
    "implementation_description": 3000,
    "gap_description":          2000,
    "remediation_plan":         3000,
    "implementation_guide":     5000,
    "title":                    300,
    "action":                   500,
    "code":                     8000,   # per code snippet body
    "findings":                 2000,
    "default":                  1000,
}

# Dangerous markers that should never appear in a code snippet returned by the
# LLM.  These would be stripped/replaced before the snippet is stored.
_DANGEROUS_CODE_PATTERNS: list[re.Pattern] = [
    re.compile(r"import\s+os\s*;?\s*os\.(system|popen|exec)", re.IGNORECASE),
    re.compile(r"eval\s*\(", re.IGNORECASE),
    re.compile(r"exec\s*\(", re.IGNORECASE),
    re.compile(r"__import__\s*\(", re.IGNORECASE),
    re.compile(r"subprocess\.(run|Popen|call|check_output)", re.IGNORECASE),
    re.compile(r"<script[\s>]", re.IGNORECASE),
    re.compile(r"javascript\s*:", re.IGNORECASE),
    re.compile(r"on\w+\s*=\s*[\"']", re.IGNORECASE),   # HTML event handlers
    re.compile(r"\brm\s+-[a-z]*r[a-z]*f\b", re.IGNORECASE),
    re.compile(r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:ba)?sh\b", re.IGNORECASE),
    re.compile(r"\bterraform\s+destroy\b", re.IGNORECASE),
    re.compile(r"\bkubectl\s+delete\b", re.IGNORECASE),
    re.compile(r"\bDROP\s+(?:TABLE|DATABASE)\b", re.IGNORECASE),
]


class LLMOutputValidator:
    """Validates and sanitises structured LLM output."""

    # -----------------------------------------------------------------------
    # Public entry points
    # -----------------------------------------------------------------------

    @classmethod
    def validate_control_id(cls, control_id: Any) -> Optional[str]:
        """
        Return the control_id if it matches the expected NIST format, else None.
        """
        if not isinstance(control_id, str):
            return None
        cid = control_id.strip().upper()
        if _CONTROL_ID_RE.match(cid):
            return cid
        logger.warning("LLM returned invalid control_id '%s' – discarded.", control_id)
        return None

    @classmethod
    def validate_implementation_status(cls, status: Any) -> str:
        """Return the status if valid, else fall back to 'not_implemented'."""
        if isinstance(status, str) and status.lower() in _VALID_IMPLEMENTATION_STATUSES:
            return status.lower()
        logger.warning("LLM returned unknown implementation_status '%s'.", status)
        return "not_implemented"

    @classmethod
    def validate_risk_level(cls, level: Any) -> str:
        """Return the risk level if valid, else fall back to 'medium'."""
        if isinstance(level, str) and level.lower() in _VALID_RISK_LEVELS:
            return level.lower()
        logger.warning("LLM returned unknown risk_level '%s'.", level)
        return "medium"

    @classmethod
    def validate_score(cls, score: Any, field: str = "score") -> float:
        """Clamp a float score to [0.0, 1.0]."""
        try:
            val = float(score)
        except (TypeError, ValueError):
            logger.warning("LLM returned non-numeric %s '%s'; defaulting to 0.0.", field, score)
            return 0.0
        if not (0.0 <= val <= 1.0):
            logger.warning("LLM %s %.4f out of [0,1]; clamping.", field, val)
            val = max(0.0, min(1.0, val))
        return val

    @classmethod
    def cap_string(cls, value: Any, field_name: str = "default") -> str:
        """Truncate a string to the configured field limit."""
        if not isinstance(value, str):
            value = str(value) if value is not None else ""
        limit = _FIELD_LIMITS.get(field_name, _FIELD_LIMITS["default"])
        if len(value) > limit:
            logger.debug("Truncating '%s' from %d to %d chars.", field_name, len(value), limit)
            value = value[:limit] + "…[truncated]"
        return value

    @classmethod
    def sanitize_code_snippet(cls, snippet: Dict[str, str]) -> Dict[str, str]:
        """
        Sanitise a single code snippet dict { language, description, code }.
        Strips dangerous patterns from the code body.
        """
        if not isinstance(snippet, dict):
            return {"language": "text", "description": "", "code": ""}

        code = str(snippet.get("code", ""))
        suspicious = False
        for pat in _DANGEROUS_CODE_PATTERNS:
            if pat.search(code):
                suspicious = True
                code = pat.sub("[REMOVED]", code)

        if suspicious:
            logger.warning("Dangerous pattern removed from LLM code snippet.")

        return {
            "language":    cls.cap_string(str(snippet.get("language", "text")), "title"),
            "description": cls.cap_string(str(snippet.get("description", "")), "description"),
            "code":        cls.cap_string(code, "code"),
        }

    @classmethod
    def sanitize_code_snippets(cls, snippets: Any) -> List[Dict[str, str]]:
        """Sanitise a list of code snippets from LLM output."""
        if not isinstance(snippets, list):
            return []
        # Cap at 5 snippets per task to limit data bloat
        return [cls.sanitize_code_snippet(s) for s in snippets[:5]]

    @classmethod
    def sanitize_string_list(cls, lst: Any, field_name: str = "default", max_items: int = 20) -> List[str]:
        """Sanitise a list of strings, capping length and count."""
        if not isinstance(lst, list):
            return []
        result = []
        for item in lst[:max_items]:
            if isinstance(item, str):
                result.append(cls.cap_string(item, field_name))
        return result

    @classmethod
    def validate_control_mapping(cls, raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Validate a single control-mapping dict from LLM output.
        Returns None if the entry should be discarded.
        """
        control_id = cls.validate_control_id(raw.get("control_id"))
        if control_id is None:
            return None

        return {
            "control_id":                control_id,
            "control_name":              cls.cap_string(raw.get("control_name", ""), "title"),
            "control_family":            cls.cap_string(str(raw.get("control_family", ""))[:3], "title"),
            "implementation_status":     cls.validate_implementation_status(raw.get("implementation_status")),
            "implementation_description": cls.cap_string(raw.get("implementation_description", ""), "implementation_description"),
            "confidence_score":          cls.validate_score(raw.get("confidence_score", 0.5), "confidence_score"),
            "evidence_artifacts":        raw.get("evidence_artifacts", []) if isinstance(raw.get("evidence_artifacts"), list) else [],
            "gaps_identified":           cls.sanitize_string_list(raw.get("gaps_identified", []), "default"),
        }

    @classmethod
    def validate_control_gap(cls, raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Validate a single control-gap dict from LLM output.
        Returns None if the entry should be discarded.
        """
        control_id = cls.validate_control_id(raw.get("control_id"))
        if control_id is None:
            return None

        risk_score = raw.get("risk_score", 50)
        try:
            risk_score = max(0, min(100, int(risk_score)))
        except (TypeError, ValueError):
            risk_score = 50

        return {
            "control_id":            control_id,
            "control_name":          cls.cap_string(raw.get("control_name", ""), "title"),
            "gap_description":       cls.cap_string(raw.get("gap_description", ""), "gap_description"),
            "risk_level":            cls.validate_risk_level(raw.get("risk_level")),
            "risk_score":            risk_score,
            "affected_requirements": cls.sanitize_string_list(raw.get("affected_requirements", []), "title"),
            "recommended_actions":   cls.sanitize_string_list(raw.get("recommended_actions", []), "description"),
        }

    @classmethod
    def validate_remediation_task(cls, raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Validate a remediation task dict from LLM output.
        Returns None if the entry should be discarded.
        """
        control_id = cls.validate_control_id(raw.get("control_id"))
        # Remediation tasks reference a control but don't *have* to carry the id
        # at parse time; only discard if explicitly invalid (not missing).
        if "control_id" in raw and control_id is None:
            logger.warning("Discarding remediation task with invalid control_id.")
            return None

        return {
            "control_id":          control_id or "",
            "title":               cls.cap_string(raw.get("title", ""), "title"),
            "description":         cls.cap_string(raw.get("description", ""), "description"),
            "priority":            cls.validate_risk_level(raw.get("priority", "medium")),
            "effort_estimate":     cls.cap_string(raw.get("effort_estimate", "medium"), "title"),
            "implementation_guide": cls.cap_string(raw.get("implementation_guide", ""), "implementation_guide"),
            "code_snippets":       cls.sanitize_code_snippets(raw.get("code_snippets", [])),
            "verification_steps":  cls.sanitize_string_list(raw.get("verification_steps", []), "description"),
        }
