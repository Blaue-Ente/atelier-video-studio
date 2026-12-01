from __future__ import annotations

import json

import httpx
import pytest

from app.errors import ValidationFailed
from app.polish import PolishHelper
from app.settings_store import LEGACY_LOCAL_MODEL, AppSettings, normalize_tiers


class _NoKeys:
    def get(self, _provider):
        return None


@pytest.mark.asyncio
async def test_polish_with_a_local_model_never_reaches_openrouter(monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        answer = {"title": "T", "description": "D", "scenes": [{"title": "A", "text": "line", "shot_prompt": "p"}]}
        return httpx.Response(200, json={"message": {"content": json.dumps(answer)}})

    result = await PolishHelper(_NoKeys(), transport=httpx.MockTransport(handler)).suggest("my script", model="ollama:qwen3:4b")
    assert hosts == ["127.0.0.1"]
    assert result["title"] == "T" and result["scenes"][0]["text"] == "line"


@pytest.mark.asyncio
async def test_vision_review_refuses_a_text_only_endpoint_before_any_call():
    from app.review import review_project

    class _Project:
        vision_model = "custom:llm"
        scenes = []

    with pytest.raises(ValidationFailed):
        await review_project(_Project(), llm=None, gallery=None, model=None, confirm=False, lint_only=False)


def test_local_tier_follows_the_model_onboarding_installed(monkeypatch):
    monkeypatch.setenv("ATELIER_LOCAL_LLM", "ollama:qwen3:4b")
    assert normalize_tiers({})["local"] == "ollama:qwen3:4b"
    assert normalize_tiers({"local": LEGACY_LOCAL_MODEL})["local"] == "ollama:qwen3:4b"
    assert normalize_tiers({"local": "ollama:llama3.1:8b"})["local"] == "ollama:llama3.1:8b"  # a real choice stays
    assert AppSettings().assist_model == "ollama:qwen3:4b"
    assert AppSettings.from_dict({"assist_model": LEGACY_LOCAL_MODEL}).assist_model == "ollama:qwen3:4b"
