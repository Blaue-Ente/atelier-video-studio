from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml

from app.providers.generic_http import GenericHttpProvider
from app.runtime import build_runtime
from app.schemas import GenerateRequest

BASE = "https://ws--ltx-video-api.us-east.modal.run"


def _spec() -> dict:
    return yaml.safe_load(Path("config/providers/modal-ltx.yaml").read_text(encoding="utf-8"))


def _rt(tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    return build_runtime(skip_disk_providers=True, include_openrouter=False, include_fal=False, load_env=False)


def test_without_base_url_the_provider_is_not_ready(tmp_path, monkeypatch):
    monkeypatch.delenv("MODAL_VIDEO_BASE_URL", raising=False)
    monkeypatch.setenv("MODAL_VIDEO_API_KEY", "v-123")
    rt = _rt(tmp_path, monkeypatch)
    provider = GenericHttpProvider(_spec(), rt.secrets, rt.paths.cache_dir)
    assert provider.base_url == "" and provider.has_key() is False
    assert provider.queue_timeout_seconds == 300


@pytest.mark.asyncio
async def test_modal_ltx_submit_poll_download_with_key(tmp_path, monkeypatch):
    monkeypatch.setenv("MODAL_VIDEO_BASE_URL", BASE)
    monkeypatch.setenv("MODAL_VIDEO_API_KEY", "v-123")
    rt = _rt(tmp_path, monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer v-123"
        assert str(request.url).startswith(BASE)
        if request.method == "POST" and request.url.path == "/v1/video/generate":
            body = json.loads(request.content)
            assert (body["width"], body["height"]) == (704, 1280)
            assert body["duration_seconds"] == 5 and body["image_base64"] == "QUJD"
            assert "image_url" not in body and "negative_prompt" not in body
            return httpx.Response(200, json={"job_id": "j1", "status": "queued"})
        if request.url.path == "/v1/video/jobs/j1":
            return httpx.Response(200, json={"job_id": "j1", "status": "completed", "video_url": "/v1/video/files/j1.mp4"})
        if request.url.path == "/v1/video/files/j1.mp4":
            return httpx.Response(200, content=b"mp4-bytes")
        return httpx.Response(500)

    provider = GenericHttpProvider(_spec(), rt.secrets, rt.paths.cache_dir, transport=httpx.MockTransport(handler))
    assert provider.has_key()
    submitted = await provider.submit(GenerateRequest(
        provider="modal-ltx", model="ltx-2.5-distilled-fp8", prompt="sea at dawn", duration=5,
        aspect_ratio="9:16", first_frame="data:image/png;base64,QUJD"))
    assert submitted.remote_id == "j1" and submitted.status == "pending"
    polled = await provider.poll(remote_id="j1", polling_url=None)
    assert polled.status == "completed"
    dest = tmp_path / "clip.mp4"
    await provider.download(remote_id="j1", polling_url=None, dest=dest, urls=polled.unsigned_urls)
    assert dest.read_bytes() == b"mp4-bytes"
    model = (await provider.list_models())[0]
    estimate = provider.estimate_cost(model, GenerateRequest(provider="modal-ltx", model=model.id, prompt="x", duration=5))
    assert estimate.known and round(estimate.amount_usd, 4) == 0.225  # GPU time incl. load and idle


@pytest.mark.asyncio
async def test_worker_retries_a_download_that_lags_behind_completed(tmp_path, monkeypatch):
    from app.db import utcnow
    from app.schemas import JobRecord, PollResult

    rt = _rt(tmp_path, monkeypatch)
    tries = []

    class FakeProvider:
        id = "fake-lag"
        display_name = "Fake"

        async def poll(self, *, remote_id, polling_url):
            return PollResult(status="completed", unsigned_urls=["/f.mp4"], content_url="/f.mp4")

        async def download(self, *, remote_id, polling_url, dest, urls=None):
            tries.append(1)
            if len(tries) < 3:
                raise RuntimeError("404 not yet on the volume")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"mp4")
            return dest

    monkeypatch.setattr(rt.registry, "get", lambda _pid: FakeProvider())
    rt.db.insert_job(JobRecord(id="job-lag", provider="fake-lag", model="m", prompt="p", status="in_progress",
                               params_json="{}", remote_job_id="r1", created_at=utcnow()))
    states = []
    for _ in range(3):
        await rt.worker._poll_one("job-lag")
        states.append(rt.db.get_job("job-lag").status)
    assert states == ["in_progress", "in_progress", "completed"]


@pytest.mark.asyncio
async def test_modal_ltx_submit_stops_at_the_monthly_modal_limit(tmp_path, monkeypatch):
    from app import modal_budget
    from app.errors import SpendCapExceeded

    monkeypatch.setenv("MODAL_VIDEO_BASE_URL", BASE)
    monkeypatch.setenv("MODAL_VIDEO_API_KEY", "v-123")
    rt = _rt(tmp_path, monkeypatch)
    calls = []
    provider = GenericHttpProvider(_spec(), rt.secrets, rt.paths.cache_dir,
                                   transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(500)))
    rt.registry.register(provider)
    modal_budget.set_outside_spend(29.95)
    with pytest.raises(SpendCapExceeded):
        await rt.service.submit({"provider": "modal-ltx", "model": "ltx-2.5-distilled-fp8", "prompt": "sea", "duration": 5,
                                 "aspect_ratio": "16:9"})
    assert calls == []


@pytest.mark.asyncio
async def test_own_endpoint_call_stops_at_the_monthly_modal_limit(monkeypatch):
    from app import modal_budget
    from app.errors import ProviderError
    from app.llm import JsonLLM, StoryboardLLM

    class _Key:
        def get(self, _provider):
            return "k-1234567"

    monkeypatch.setenv("CUSTOM_LLM_BASE_URL", "https://ws--bggpt27b-server.us-east.modal.direct/v1")
    modal_budget.set_outside_spend(30)
    calls = []
    llm = JsonLLM(_Key(), transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(500)))
    with pytest.raises(ProviderError) as error:
        await llm.complete(model="custom:llm", system="s", user="u", schema=StoryboardLLM, retries=0)
    assert error.value.status_code == 402 and calls == []
