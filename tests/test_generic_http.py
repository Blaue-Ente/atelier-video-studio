from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml

from app.providers.generic_http import GenericHttpProvider
from app.runtime import build_runtime
from app.schemas import GenerateRequest


def _spec() -> dict:
    raw = Path("config/providers/novita.example.yaml").read_text(encoding="utf-8")
    spec = yaml.safe_load(raw)
    spec["unverified"] = True
    return spec


@pytest.mark.asyncio
async def test_novita_template_submit_poll(tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    rt = build_runtime(skip_disk_providers=True, include_openrouter=False, include_fal=False, load_env=False)
    rt.secrets.set(_spec()["id"], "novita-test-key")

    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if request.method == "POST" and path.endswith("/vidu-q3-pro-t2v"):
            body = json.loads(request.content)
            assert body["prompt"] == "studio product spin"
            assert body["audio"] is True
            return httpx.Response(200, json={"task_id": "tid-1"})
        if request.method == "GET" and path.endswith("/task-result"):
            assert request.url.params.get("task_id") == "tid-1"
            return httpx.Response(
                200,
                json={
                    "task": {"task_id": "tid-1", "status": "TASK_STATUS_SUCCEED", "reason": ""},
                    "videos": [{"video_url": "https://cdn.example/v.mp4"}],
                },
            )
        if request.method == "GET" and "cdn.example" in str(request.url):
            return httpx.Response(200, content=b"novita-bytes")
        return httpx.Response(500, json={"error": "unexpected"})

    provider = GenericHttpProvider(
        _spec(),
        rt.secrets,
        rt.paths.cache_dir,
        transport=httpx.MockTransport(handler),
    )
    models = await provider.list_models()
    assert models[0].id == "vidu-q3-pro-t2v"
    submitted = await provider.submit(
        GenerateRequest(
            provider="novita",
            model="vidu-q3-pro-t2v",
            prompt="studio product spin",
            duration=5,
            generate_audio=True,
        )
    )
    assert submitted.remote_id == "tid-1"
    polled = await provider.poll(remote_id="tid-1", polling_url=None)
    assert polled.status == "completed"
    assert polled.unsigned_urls[0].endswith("/v.mp4")
    dest = tmp_path / "clip.mp4"
    await provider.download(remote_id="tid-1", polling_url=None, dest=dest, urls=polled.unsigned_urls)
    assert dest.read_bytes() == b"novita-bytes"
    cancel = await provider.cancel(remote_id="tid-1", polling_url=None)
    assert cancel.supported is False
    assert all("novita-test-key" not in str(c.headers) or c.headers.get("Authorization") == "Bearer novita-test-key" for c in calls)


@pytest.mark.asyncio
async def test_nvidia_template_uses_seconds_and_size(tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    rt = build_runtime(skip_disk_providers=True, include_openrouter=False, include_fal=False, load_env=False)
    spec = yaml.safe_load(Path("config/providers/nvidia.example.yaml").read_text(encoding="utf-8"))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content)
            assert body["seconds"] == 4
            assert body["size"] == "1280x720"
            return httpx.Response(200, json={"id": "vid_1", "status": "queued"})
        if request.method == "GET" and request.url.path.endswith("/vid_1"):
            return httpx.Response(200, json={"id": "vid_1", "status": "completed", "url": "https://n/v.mp4"})
        return httpx.Response(404)

    provider = GenericHttpProvider(spec, rt.secrets, rt.paths.cache_dir, transport=httpx.MockTransport(handler))
    submitted = await provider.submit(
        GenerateRequest(provider="nvidia", model="wan-ai/wan2.2", prompt="cat", duration=4, size="1280x720")
    )
    assert submitted.status == "pending"
    polled = await provider.poll(remote_id="vid_1", polling_url=None)
    assert polled.status == "completed"


def _h3_spec() -> dict:
    raw = Path("config/providers/novita.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(raw)


@pytest.mark.asyncio
async def test_novita_h3_submit_poll_download(tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("NOVITA_API_KEY", "novita-test-key")
    rt = build_runtime(skip_disk_providers=True, include_openrouter=False, include_fal=False, load_env=False)
    rt.secrets.set("novita", "novita-test-key")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/v2/video_generation"):
            assert request.headers.get("Authorization") == "Bearer novita-test-key"
            body = json.loads(request.content)
            assert body["model"] == "MiniMax-H3-Max"
            assert body["content"][0]["text"] == "a red apple on a table"
            assert body["resolution"] == "480P"
            assert body["duration"] == 5
            assert body["ratio"] == "16:9"
            return httpx.Response(200, json={"task_id": "427916141998479"})
        if request.method == "GET" and path.endswith("/query/video_generation/427916141998479"):
            return httpx.Response(
                200,
                json={
                    "task": {
                        "id": "427916141998479",
                        "status": "succeeded",
                        "content": {"url": "https://cdn.example/h3.mp4"},
                        "resolution": "480P",
                        "duration": 5,
                        "usage": {"output_seconds": 5, "input_seconds": 0},
                    }
                },
            )
        if request.method == "GET" and "cdn.example" in str(request.url):
            assert "Authorization" not in request.headers
            return httpx.Response(200, content=b"h3-bytes")
        return httpx.Response(500, json={"error": "unexpected"})

    provider = GenericHttpProvider(
        _h3_spec(),
        rt.secrets,
        rt.paths.cache_dir,
        transport=httpx.MockTransport(handler),
    )
    models = await provider.list_models()
    assert [m.id for m in models] == ["MiniMax-H3-Max", "MiniMax-H3"]
    submitted = await provider.submit(
        GenerateRequest(
            provider="novita",
            model="MiniMax-H3-Max",
            prompt="a red apple on a table",
            duration=5,
            resolution="480P",
            aspect_ratio="16:9",
        )
    )
    assert submitted.remote_id == "427916141998479"
    polled = await provider.poll(remote_id="427916141998479", polling_url=None)
    assert polled.status == "completed"
    assert polled.unsigned_urls[0].endswith("/h3.mp4")
    dest = tmp_path / "clip.mp4"
    await provider.download(
        remote_id="427916141998479",
        polling_url=None,
        dest=dest,
        urls=polled.unsigned_urls,
    )
    assert dest.read_bytes() == b"h3-bytes"


def test_bundled_novita_is_verified_h3():
    spec = yaml.safe_load(Path("config/providers/novita.yaml").read_text(encoding="utf-8"))
    assert spec["unverified"] is False
    assert spec["id"] == "novita"
    assert spec["download"]["send_auth"] is False
    retired = Path("config/providers/novita.example.yaml").read_text(encoding="utf-8")
    assert "RETIRED" in retired


def test_image_model_entry_declares_max_input_images():
    from app.cast_refs import effective_limit
    from app.providers.generic_http_image import _to_image_model
    from app.schemas import VideoModel

    declared = _to_image_model(VideoModel(id="m", name="M", provider="p", extra={"input_images": True, "max_input_images": 1}))
    assert declared.max_input_images == 1 and effective_limit(declared) == 1
    assert _to_image_model(VideoModel(id="m", name="M", provider="p", extra={"max_input_images": "3"})).max_input_images == 3
    for bad in ("many", True, None):
        silent = _to_image_model(VideoModel(id="m", name="M", provider="p", extra={"max_input_images": bad}))
        assert silent.max_input_images is None and effective_limit(silent) == 4
