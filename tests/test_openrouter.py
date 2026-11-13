from __future__ import annotations

import json

import httpx
import pytest

from app.errors import ProviderError
from app.providers.openrouter import OpenRouterProvider
from app.runtime import build_runtime
from app.schemas import GenerateRequest


MODELS_PAYLOAD = {
    "data": [
        {
            "id": "google/veo-3.1",
            "name": "Google: Veo 3.1",
            "supported_durations": [4, 6, 8],
            "supported_resolutions": ["720p", "1080p"],
            "supported_aspect_ratios": ["16:9", "9:16"],
            "pricing_skus": {"per-video-second": "0.50", "per-video-second-1080p": "0.75"},
            "allowed_passthrough_parameters": ["output_config"],
            "generate_audio": True,
        }
    ]
}


def _runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    rt = build_runtime(skip_disk_providers=True, include_openrouter=True, load_env=False)
    rt.secrets.set("openrouter", "sk-or-v1-TESTKEYNOTREAL000")
    return rt


def _provider(rt, handler) -> OpenRouterProvider:
    return OpenRouterProvider(rt.secrets, rt.paths.cache_dir, transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_list_models_submit_poll_download(tmp_path, monkeypatch):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if request.method == "GET" and path.endswith("/videos/models"):
            return httpx.Response(200, json=MODELS_PAYLOAD)
        if request.method == "POST" and path.endswith("/videos"):
            body = json.loads(request.content)
            assert body["model"] == "google/veo-3.1"
            assert body["prompt"] == "a misty forest"
            assert body["frame_images"][0]["frame_type"] == "first_frame"
            return httpx.Response(
                202, json={"id": "job-abc", "polling_url": "/api/v1/videos/job-abc", "status": "pending"}
            )
        if request.method == "GET" and path.endswith("/videos/job-abc"):
            return httpx.Response(
                200,
                json={
                    "id": "job-abc",
                    "status": "completed",
                    "unsigned_urls": ["https://openrouter.example/api/v1/videos/job-abc/content?index=0"],
                    "usage": {"cost": 0.25, "is_byok": False},
                },
            )
        if request.method == "GET" and "content" in path:
            return httpx.Response(200, content=b"mp4-bytes")
        if request.method == "DELETE":
            return httpx.Response(404, json={"error": {"message": "not found"}})
        return httpx.Response(500, json={"error": {"message": f"unexpected {request.method} {path}"}})

    rt = _runtime(tmp_path, monkeypatch)
    provider = _provider(rt, handler)
    models = await provider.list_models(force_refresh=True)
    assert models[0].id == "google/veo-3.1"
    assert models[0].supported_aspect_ratios == ["16:9", "9:16"]

    req = GenerateRequest(
        provider="openrouter",
        model="google/veo-3.1",
        prompt="a misty forest",
        duration=8,
        resolution="720p",
        aspect_ratio="16:9",
        first_frame="data:image/png;base64,aaa",
    )
    submitted = await provider.submit(req)
    assert submitted.remote_id == "job-abc"
    assert submitted.polling_url.endswith("/videos/job-abc")

    polled = await provider.poll(remote_id="job-abc", polling_url=submitted.polling_url)
    assert polled.status == "completed"
    assert polled.cost_usd == 0.25

    dest = tmp_path / "out.mp4"
    saved = await provider.download(
        remote_id="job-abc", polling_url=None, dest=dest, urls=polled.unsigned_urls
    )
    assert saved.read_bytes() == b"mp4-bytes"

    cancel = await provider.cancel(remote_id="job-abc", polling_url=None)
    assert cancel.supported is False

    auth_headers = [c.headers.get("Authorization") for c in calls if c.headers.get("Authorization")]
    assert auth_headers
    assert all(h == "Bearer sk-or-v1-TESTKEYNOTREAL000" for h in auth_headers)


@pytest.mark.asyncio
async def test_maps_402(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, json={"error": {"message": "Insufficient credits"}})

    rt = _runtime(tmp_path, monkeypatch)
    provider = _provider(rt, handler)
    req = GenerateRequest(provider="openrouter", model="google/veo-3.1", prompt="x")
    with pytest.raises(ProviderError) as exc:
        await provider.submit(req)
    assert exc.value.kind == "credits"
    assert exc.value.status_code == 402


@pytest.mark.asyncio
async def test_maps_400_supported_values(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"message": "Invalid duration. Supported: 4, 6, 8", "supported": [4, 6, 8]}},
        )

    rt = _runtime(tmp_path, monkeypatch)
    provider = _provider(rt, handler)
    req = GenerateRequest(provider="openrouter", model="google/veo-3.1", prompt="x", duration=5)
    with pytest.raises(ProviderError) as exc:
        await provider.submit(req)
    assert exc.value.kind == "validation"
    assert "4, 6, 8" in exc.value.message


@pytest.mark.asyncio
async def test_content_policy_from_failed_poll(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"id": "job-abc", "status": "failed", "error": "Content policy violation"},
        )

    rt = _runtime(tmp_path, monkeypatch)
    provider = _provider(rt, handler)
    polled = await provider.poll(remote_id="job-abc", polling_url=None)
    assert polled.status == "failed"
    assert "policy" in (polled.error or "").lower()
