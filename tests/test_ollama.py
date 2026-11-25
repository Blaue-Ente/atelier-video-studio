from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.errors import ProviderError
from app.llm import JsonLLM, StoryboardLLM, is_ollama_model
from app.secrets import SecretStore


class _NoSecrets:
    def get(self, _provider):  # pragma: no cover - must never be called for ollama
        raise AssertionError("Ollama calls must not read an API key")


def _ok_transport(seen: list[dict], content: str):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"url": str(request.url), "body": json.loads(request.content)})
        return httpx.Response(200, json={"message": {"role": "assistant", "content": content}})

    return httpx.MockTransport(handler)


def test_prefix_detection():
    assert is_ollama_model("ollama:qwen2.5:7b")
    assert not is_ollama_model("x-ai/grok-4-fast")
    assert not is_ollama_model("")


@pytest.mark.asyncio
async def test_ollama_json_call_strips_prefix_and_needs_no_key(monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    seen: list[dict] = []
    llm = JsonLLM(_NoSecrets(), transport=_ok_transport(seen, '{"beats": []}'))
    parsed, status = await llm.complete(
        model="ollama:qwen2.5:7b",
        system="sys",
        user="hi",
        schema=StoryboardLLM,
        retries=0,
    )
    assert status == "ok"
    assert parsed is not None and parsed.beats == []
    call = seen[0]
    assert call["url"] == "http://127.0.0.1:11434/api/chat"
    assert call["body"]["model"] == "qwen2.5:7b"
    assert call["body"]["format"] == "json"
    assert call["body"]["stream"] is False
    assert call["body"]["messages"][0] == {"role": "system", "content": "sys"}


@pytest.mark.asyncio
async def test_ollama_vision_sends_raw_base64(monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    seen: list[dict] = []
    png = base64.b64encode(b"\x89PNG-test").decode()
    llm = JsonLLM(_NoSecrets(), transport=_ok_transport(seen, '{"match": 4}'))
    await llm.complete(
        model="ollama:qwen2.5vl:7b",
        system="s",
        user="u",
        schema=StoryboardLLM,
        images=[f"data:image/png;base64,{png}"],
        retries=0,
    )
    assert seen[0]["body"]["messages"][1]["images"] == [png]


@pytest.mark.asyncio
async def test_ollama_respects_ollama_host(monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "http://10.0.0.5:11500/")
    seen: list[dict] = []
    llm = JsonLLM(_NoSecrets(), transport=_ok_transport(seen, '{"beats": []}'))
    await llm.complete(model="ollama:qwen2.5:3b", system="s", user="u", schema=StoryboardLLM, retries=0)
    assert seen[0]["url"] == "http://10.0.0.5:11500/api/chat"


@pytest.mark.asyncio
async def test_ollama_out_of_gpu_memory_retries_on_cpu_and_remembers(monkeypatch):
    """A 12B model with an 8k context does not fit a 4 GB card; the CPU and system RAM still can run it."""
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if body["options"].get("num_gpu") != 0:
            return httpx.Response(500, json={"error": "llama-server reported out-of-memory during startup: CUDA error: out of memory"})
        return httpx.Response(200, json={"message": {"content": '{"beats": []}'}})

    llm = JsonLLM(_NoSecrets(), transport=httpx.MockTransport(handler))
    parsed, status = await llm.complete(model="ollama:gemma4:12b", system="s", user="u", schema=StoryboardLLM, retries=0)
    assert status == "ok"
    assert [b["options"].get("num_gpu") for b in seen] == [None, 0]
    await llm.complete(model="ollama:gemma4:12b", system="s", user="u", schema=StoryboardLLM, retries=0)
    assert seen[-1]["options"]["num_gpu"] == 0 and len(seen) == 3  # straight to the CPU the second time


@pytest.mark.asyncio
async def test_ollama_timeout_says_the_model_is_slow_not_missing(monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)

    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    llm = JsonLLM(_NoSecrets(), transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as exc:
        await llm.complete(model="ollama:big:12b", system="s", user="u", schema=StoryboardLLM, retries=0)
    assert "not reachable" not in str(exc.value)
    assert "big:12b" in str(exc.value) and "minutes" in str(exc.value)


@pytest.mark.asyncio
async def test_ollama_unreachable_is_a_clear_provider_error(monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)

    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    llm = JsonLLM(_NoSecrets(), transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as exc:
        await llm.complete(model="ollama:qwen2.5:7b", system="s", user="u", schema=StoryboardLLM, retries=0)
    assert "Ollama is not reachable" in str(exc.value)
