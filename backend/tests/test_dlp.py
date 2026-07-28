import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models import EvidenceType
from app.security.dlp import DLPRedactor
from app.services.gemini_service import GeminiService


def test_redacts_credentials_and_regulated_identifiers():
    text = "\n".join([
        "api_key=super-secret-value",
        "Authorization: Bearer abcdefghijklmnopqrstuvwxyz",
        "AWS key: AKIAIOSFODNN7EXAMPLE",
        "SSN: 123-45-6789",
        "Card: 4111 1111 1111 1111",
    ])

    result = DLPRedactor.redact(text)

    assert "super-secret-value" not in result.text
    assert "abcdefghijklmnopqrstuvwxyz" not in result.text
    assert "AKIAIOSFODNN7EXAMPLE" not in result.text
    assert "123-45-6789" not in result.text
    assert "4111 1111 1111 1111" not in result.text
    assert result.redaction_count == 5
    assert result.findings == {
        "aws_access_key": 1,
        "bearer_token": 1,
        "credential": 1,
        "us_ssn": 1,
        "payment_card": 1,
    }


def test_preserves_benign_compliance_content():
    text = (
        "The password policy requires 14 characters. "
        "Control AC-2 is reviewed every 90 days."
    )

    result = DLPRedactor.redact(text)

    assert result.text == text
    assert result.findings == {}


def test_does_not_redact_invalid_payment_card_number():
    text = "Asset identifier 4111 1111 1111 1112"

    result = DLPRedactor.redact(text)

    assert result.text == text
    assert result.redaction_count == 0


def test_redacts_multiline_private_key():
    text = """Certificate material:
-----BEGIN PRIVATE KEY-----
not-real-key-material
-----END PRIVATE KEY-----
"""

    result = DLPRedactor.redact(text)

    assert "not-real-key-material" not in result.text
    assert result.findings == {"private_key": 1}


@pytest.mark.asyncio
async def test_evidence_secret_is_redacted_before_model_and_storage():
    service = object.__new__(GeminiService)
    service._semaphore = asyncio.Semaphore(1)
    model_response = SimpleNamespace(text="Summary of the sanitized configuration.")
    generate_content = AsyncMock(return_value=model_response)
    service.client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    )
    service.model_name = "gemini-test"
    service.generation_config = None
    service.begin_call_budget(1)
    secret = "super-secret-value"

    artifact = await service._analyze_single_file(
        0,
        {
            "filename": "config.txt",
            "type": EvidenceType.CONFIG_FILE,
            "text": f"api_key={secret}\nlogging=enabled",
            "metadata": {},
        },
    )

    model_input = generate_content.await_args.kwargs["contents"]
    assert secret not in "\n".join(part for part in model_input if isinstance(part, str))
    assert secret not in (artifact.extracted_text or "")
    assert "[REDACTED:CREDENTIAL]" in (artifact.extracted_text or "")