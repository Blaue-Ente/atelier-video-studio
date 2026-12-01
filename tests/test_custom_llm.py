from __future__ import annotations

import json

import httpx
import pytest

from app.errors import MissingApiKey, ProviderError
from app.llm import JsonLLM, StoryboardLLM, is_custom_model


class _Secrets:
    def __init__(self, key):
        self.key = key

    def get(self, provider):
        assert provider == "custom-llm"
        return self.key


def _transport(seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"url": str(request.url), "auth": request.headers.get("authorization"),
                     "body": json.loads(request.content)})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"beats": []}'}}]})

    return httpx.MockTransport(handler)


def test_prefix_detection():
    assert is_custom_model("custom:llm")
    assert not is_custom_model("ollama:qwen3:4b")


@pytest.mark.asyncio
async def test_custom_call_uses_base_url_key_and_bare_model(monkeypatch):
    monkeypatch.setenv("CUSTOM_LLM_BASE_URL", "https://example.modal.direct/v1/")
    seen: list[dict] = []
    llm = JsonLLM(_Secrets("test-key-123"), transport=_transport(seen))
    parsed, status = await llm.complete(model="custom:llm", system="s", user="u", schema=StoryboardLLM, retries=0)
    assert status == "ok" and parsed is not None
    assert seen[0]["url"] == "https://example.modal.direct/v1/chat/completions"
    assert seen[0]["auth"] == "Bearer test-key-123"
    assert seen[0]["body"]["model"] == "llm"


@pytest.mark.asyncio
async def test_custom_call_needs_url_and_key(monkeypatch):
    monkeypatch.delenv("CUSTOM_LLM_BASE_URL", raising=False)
    with pytest.raises(ProviderError):
        await JsonLLM(_Secrets("k" * 10)).complete(model="custom:llm", system="s", user="u", schema=StoryboardLLM, retries=0)
    monkeypatch.setenv("CUSTOM_LLM_BASE_URL", "https://example/v1")
    with pytest.raises(MissingApiKey):
        await JsonLLM(_Secrets(None)).complete(model="custom:llm", system="s", user="u", schema=StoryboardLLM, retries=0)
