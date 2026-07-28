

import sys
import os
import uuid
# Ensure 'app' is importable when running pytest from backend root
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
# Load test environment variables before importing app
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), '../.env.test'))

import pytest
from httpx import AsyncClient
from httpx import ASGITransport
from app import main as main_module
from app.main import app

import asyncio


@pytest.mark.asyncio
async def test_status_endpoint_invalid_id():
    """Non-UUID session IDs should return 400 (input validation hardening)."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        response = await ac.get("/api/status/test-id")
        assert response.status_code == 400


@pytest.mark.asyncio
async def test_status_endpoint_valid_uuid_no_token():
    """Valid UUID session IDs with no token should return 401."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        valid_uuid = str(uuid.uuid4())
        response = await ac.get(f"/api/status/{valid_uuid}")
        assert response.status_code == 401


@pytest.mark.asyncio
async def test_status_endpoint_valid_uuid_wrong_token():
    """Valid UUID with a wrong token should return 401."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        valid_uuid = str(uuid.uuid4())
        response = await ac.get(
            f"/api/status/{valid_uuid}",
            headers={"X-Session-Token": str(uuid.uuid4())}
        )
        assert response.status_code == 401


@pytest.mark.asyncio
async def test_analyze_endpoint():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        files = {"file": ("dummy.txt", b"dummy content")}
        response = await ac.post("/api/analyze", files=files)
        assert response.status_code in (200, 422)


@pytest.mark.asyncio
async def test_production_analyze_requires_access_key(monkeypatch):
    monkeypatch.setattr(main_module.settings, "environment", "production")
    monkeypatch.setattr(main_module.settings, "analysis_api_key", "expected-key")
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        response = await ac.post(
            "/api/analyze",
            files={"files": ("evidence.txt", b"evidence", "text/plain")},
        )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid analysis access key."


@pytest.mark.asyncio
async def test_production_analyze_rejects_wrong_access_key(monkeypatch):
    monkeypatch.setattr(main_module.settings, "environment", "production")
    monkeypatch.setattr(main_module.settings, "analysis_api_key", "expected-key")
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        response = await ac.post(
            "/api/analyze",
            headers={"X-Analysis-Key": "wrong-key"},
            files={"files": ("evidence.txt", b"evidence", "text/plain")},
        )

    assert response.status_code == 401
