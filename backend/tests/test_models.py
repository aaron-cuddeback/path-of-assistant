"""Tests for the static allowlisted Gemini model list and /api/models endpoint."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import cli_models
from app import main as main_mod
from app.ai.mcp_chat import ALLOWED_GEMINI_MODEL_IDS


def test_list_cli_models_returns_static_gemini_allowlist():
    models = cli_models.list_cli_models("gemini")
    assert {m["id"] for m in models} == ALLOWED_GEMINI_MODEL_IDS
    assert cli_models.list_cli_models("claude") == []
    assert cli_models.list_cli_models("agy") == []


def test_models_endpoint_allows_only_gemini():
    client = TestClient(main_mod.app)
    res = client.get("/api/models", params={"cli": "gemini"})
    assert res.status_code == 200
    assert {m["id"] for m in res.json()["models"]} == ALLOWED_GEMINI_MODEL_IDS
    assert client.get("/api/models", params={"cli": "codex"}).status_code == 422
    assert client.get("/api/models", params={"cli": "claude"}).status_code == 422
