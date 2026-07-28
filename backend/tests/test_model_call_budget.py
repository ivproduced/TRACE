from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.gemini_service import GeminiService, ModelCallBudgetExceeded


@pytest.mark.asyncio
async def test_model_call_budget_rejects_call_over_limit():
    service = object.__new__(GeminiService)
    generate_content = AsyncMock(return_value="ok")
    service.client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    )
    service.model_name = "gemini-test"
    service.generation_config = None
    budget = service.begin_call_budget(1)

    assert await service._generate_content("first") == "ok"
    with pytest.raises(ModelCallBudgetExceeded):
        await service._generate_content("second")

    assert budget.used == 1
    assert budget.exhausted is True
    generate_content.assert_awaited_once_with(
        model="gemini-test",
        contents="first",
        config=None,
    )


def test_normalize_content_converts_inline_image():
    normalized = GeminiService._normalize_content([
        "prompt",
        {"mime_type": "image/jpeg", "data": b"image-bytes"},
    ])

    assert normalized[0] == "prompt"
    assert normalized[1].inline_data.mime_type == "image/jpeg"
    assert normalized[1].inline_data.data == b"image-bytes"