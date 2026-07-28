"""Local DLP redaction for evidence sent to external model providers."""

import re
from dataclasses import dataclass
from typing import Callable, Dict, Match, Pattern


@dataclass(frozen=True)
class DLPRedactionResult:
    """Redacted text and non-sensitive finding counts."""

    text: str
    findings: Dict[str, int]

    @property
    def redaction_count(self) -> int:
        return sum(self.findings.values())


class DLPRedactor:
    """Redact high-confidence credentials and regulated identifiers."""

    # Each entry is (category name, regex). Order matters: private keys/JWTs/
    # bearer tokens are matched before the generic "credential" pattern so
    # they get a more specific [REDACTED:...] label.
    _PATTERNS: tuple[tuple[str, Pattern[str]], ...] = (
        (
            # PEM-encoded private key blocks (e.g. "-----BEGIN RSA PRIVATE KEY-----")
            "private_key",
            re.compile(
                r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?"
                r"-----END [A-Z0-9 ]*PRIVATE KEY-----",
                re.DOTALL,
            ),
        ),
        # AWS access key IDs ("AKIA..."/"ASIA..." + 16 alphanumerics)
        ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
        # Google API keys ("AIza" prefix + 35 chars)
        ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
        (
            # JSON Web Tokens (three base64url segments separated by dots)
            "jwt",
            re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
        ),
        (
            # HTTP "Authorization: Bearer <token>" style tokens
            "bearer_token",
            re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE),
        ),
        (
            # Generic "key/secret/password/token = value" assignments, e.g. api_key: "abc123..."
            "credential",
            re.compile(
                r"\b(api[_-]?key|secret|password|passwd|token|client[_-]?secret)"
                r"(\s*[:=]\s*)([\"']?)([^\s\"'#,;]{8,})([\"']?)",
                re.IGNORECASE,
            ),
        ),
        # US Social Security Numbers (###-##-####)
        ("us_ssn", re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")),
    )

    # Candidate payment card numbers (12-19 digits, optionally grouped with
    # spaces/dashes); confirmed via the Luhn checksum before redaction to
    # avoid false positives on arbitrary long numbers.
    _PAYMENT_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")

    @classmethod
    def redact(cls, text: str) -> DLPRedactionResult:
        """
        Run all DLP patterns over `text` and replace matches with
        `[REDACTED:<CATEGORY>]` placeholders. Returns the redacted text plus
        a per-category count of how many matches were found/redacted.
        """

        findings: Dict[str, int] = {}
        redacted = text

        for category, pattern in cls._PATTERNS:
            replacement: str | Callable[[Match[str]], str]
            if category == "credential":
                replacement = cls._replace_named_credential
            else:
                replacement = f"[REDACTED:{category.upper()}]"
            redacted, count = pattern.subn(replacement, redacted)
            if count:
                findings[category] = findings.get(category, 0) + count

        card_count = 0

        def replace_payment_card(match: Match[str]) -> str:
            nonlocal card_count
            replacement = cls._replace_payment_card(match)
            if replacement != match.group(0):
                card_count += 1
            return replacement

        redacted = cls._PAYMENT_CARD_RE.sub(replace_payment_card, redacted)
        if card_count:
            findings["payment_card"] = card_count

        return DLPRedactionResult(text=redacted, findings=findings)

    @staticmethod
    def _replace_named_credential(match: Match[str]) -> str:
        """Replacement callback for the generic "credential" pattern: keeps the key name/separator, redacts only the value."""
        return f"{match.group(1)}{match.group(2)}[REDACTED:CREDENTIAL]"

    @staticmethod
    def _replace_payment_card(match: Match[str]) -> str:
        """Replacement callback for candidate card numbers: only redact if the digits pass the Luhn checksum, otherwise leave as-is."""
        digits = re.sub(r"\D", "", match.group(0))
        if not DLPRedactor._passes_luhn(digits):
            return match.group(0)
        return "[REDACTED:PAYMENT_CARD]"

    @staticmethod
    def _passes_luhn(digits: str) -> bool:
        """Standard Luhn checksum used to confirm a digit string looks like a real payment card number."""
        if not 13 <= len(digits) <= 19 or len(set(digits)) == 1:
            return False
        checksum = 0
        parity = len(digits) % 2
        for index, character in enumerate(digits):
            value = int(character)
            if index % 2 == parity:
                value *= 2
                if value > 9:
                    value -= 9
            checksum += value
        return checksum % 10 == 0