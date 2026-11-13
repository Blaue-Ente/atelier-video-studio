from __future__ import annotations

import csv
import json
from pathlib import Path

import httpx
import pytest

from app.bench import run_bench_i2v
from app.cli import main
from app.errors import ProviderError, ValidationFailed
from app.providers.fal import (
    DEFAULT_I2V_MODEL,
    FAL_MODELS,
    FalProvider,
    build_fal_body,
    catalog_i2v_ids,
)
from app.redact import redact_text
from app.runtime import build_runtime
from app.schemas import GenerateRequest
from tests.conftest import TINY_PNG

FAL_KEY = "fal-test-key-NOT-A-REAL-SECRET"
CDN_URL = "https://v3b.fal.media/files/b/clip.mp4"
STATUS_URL = "https://queue.fal.run/minimax/h3-max-turbo/requests/req-1/status"
RESULT_URL = "https://queue.fal.run/minimax/h3-max-turbo/requests/req-1"
CANCEL_URL = "https://queue.fal.run/minimax/h3-max-turbo/requests/req-1/cancel"


def _runtime(tmp_path, monkeypatch, *, fal_env: str | None = "FAL_KEY"):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.delenv("FAL_KEY", raising=False)
    monkeypatch.delenv("FAL_API_KEY", raising=False)
    rt = build_runtime(
        skip_disk_providers=True,
        include_openrouter=False,
        include_fal=True,
        load_env=False,
    )
    if fal_env:
        monkeypatch.setenv(fal_env, FAL_KEY)
        rt.secrets.reload()
    return rt


def _provider(rt, handler) -> FalProvider:
    return FalProvider(rt.secrets, rt.paths.cache_dir, transport=httpx.MockTransport(handler))


def _queue_handler(calls: list[httpx.Request], *, poll_status: str = "COMPLETED"):
    polls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        host = request.url.host
        if request.method == "POST" and path.endswith("/image-to-video"):
            body = json.loads(request.content)
            assert body["prompt"]
            assert body["image_url"].startswith("data:image")
            assert body.get("duration") == 5
            if "resolution" in body:
                assert body["resolution"] == "768P"
            assert body["prompt_expansion_mode"] == "disabled"
            return httpx.Response(
                200,
                json={
                    "request_id": "req-1",
                    "status_url": STATUS_URL,
                    "response_url": RESULT_URL,
                    "cancel_url": CANCEL_URL,
                    "queue_position": 0,
                },
            )
        if request.method == "GET" and path.endswith("/status"):
            polls["n"] += 1
            status = "IN_PROGRESS" if polls["n"] == 1 and poll_status == "COMPLETED" else poll_status
            payload = {
                "status": status,
                "request_id": "req-1",
                "response_url": RESULT_URL,
            }
            if status == "IN_QUEUE":
                payload["queue_position"] = 2
            if status == "COMPLETED":
                payload["metrics"] = {"inference_time": 4.2}
            return httpx.Response(200, json=payload)
        if request.method == "GET" and path.endswith("/requests/req-1"):
            return httpx.Response(
                200,
                json={"video": {"url": CDN_URL, "content_type": "video/mp4", "file_name": "clip.mp4"}},
            )
        if request.method == "GET" and host and host.endswith("fal.media"):
            assert request.headers.get("Authorization") is None
            return httpx.Response(200, content=b"mp4-bytes-from-fal")
        if request.method == "PUT" and path.endswith("/cancel"):
            return httpx.Response(200, json={"status": "OK"})
        return httpx.Response(500, json={"error": f"unexpected {request.method} {path}"})

    return handler


@pytest.mark.asyncio
async def test_fal_list_submit_poll_download_cancel(tmp_path, monkeypatch):
    calls: list[httpx.Request] = []
    rt = _runtime(tmp_path, monkeypatch)
    provider = _provider(rt, _queue_handler(calls))
    models = await provider.list_models()
    ids = [m.id for m in models]
    assert DEFAULT_I2V_MODEL in ids
    assert "fal-ai/wan/v2.2-5b/text-to-video/fast-wan" in ids
    assert "fal-ai/wan/v2.2-a14b/text-to-video/turbo" in ids
    assert "fal-ai/ltxv-13b-098-distilled/image-to-video" in ids
    turbo = next(m for m in models if m.id == DEFAULT_I2V_MODEL)
    assert turbo.pricing_skus["per-video-second"] == "0.015"
    req = GenerateRequest(
        provider="fal",
        model=DEFAULT_I2V_MODEL,
        prompt="camera eases forward through rain",
        duration=5,
        resolution="720p",
        first_frame="data:image/png;base64,aaa",
    )
    estimate = provider.estimate_cost(turbo, req)
    assert estimate.known is True
    assert estimate.amount_usd == 0.075

    submitted = await provider.submit(req)
    assert submitted.remote_id == "req-1"
    assert submitted.status == "pending"
    assert submitted.polling_url == STATUS_URL

    first = await provider.poll(remote_id="req-1", polling_url=submitted.polling_url)
    assert first.status == "in_progress"

    done = await provider.poll(remote_id="req-1", polling_url=submitted.polling_url)
    assert done.status == "completed"
    assert done.unsigned_urls == [CDN_URL]

    dest = tmp_path / "out.mp4"
    saved = await provider.download(
        remote_id="req-1", polling_url=submitted.polling_url, dest=dest, urls=done.unsigned_urls
    )
    assert saved.read_bytes() == b"mp4-bytes-from-fal"

    cancel = await provider.cancel(remote_id="req-1", polling_url=submitted.polling_url)
    assert cancel.ok is True

    authed = [c for c in calls if c.headers.get("Authorization")]
    assert authed
    assert all(c.headers.get("Authorization") == f"Key {FAL_KEY}" for c in authed)
    cdn = [c for c in calls if c.url.host and c.url.host.endswith("fal.media")]
    assert cdn
    assert all(c.headers.get("Authorization") is None for c in cdn)
    joined = " ".join(str(c.url) for c in calls)
    assert FAL_KEY not in joined


@pytest.mark.asyncio
async def test_fal_accepts_fal_api_key_alias(tmp_path, monkeypatch):
    calls: list[httpx.Request] = []
    rt = _runtime(tmp_path, monkeypatch, fal_env="FAL_API_KEY")
    assert rt.secrets.get("fal") == FAL_KEY
    assert rt.secrets.present()["fal"] is True
    provider = _provider(rt, _queue_handler(calls))
    req = GenerateRequest(
        provider="fal",
        model=DEFAULT_I2V_MODEL,
        prompt="x",
        duration=5,
        first_frame="data:image/png;base64,aaa",
    )
    await provider.submit(req)
    assert calls[0].headers.get("Authorization") == f"Key {FAL_KEY}"


@pytest.mark.asyncio
async def test_fal_maps_failed_completed(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"status": "COMPLETED", "error": "Content policy violation", "request_id": "req-1"},
        )

    rt = _runtime(tmp_path, monkeypatch)
    provider = _provider(rt, handler)
    polled = await provider.poll(remote_id="req-1", polling_url=STATUS_URL)
    assert polled.status == "failed"
    assert "policy" in (polled.error or "").lower()


@pytest.mark.asyncio
async def test_fal_http_error(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, json={"error": {"message": "Insufficient credits"}})

    rt = _runtime(tmp_path, monkeypatch)
    provider = _provider(rt, handler)
    req = GenerateRequest(provider="fal", model=DEFAULT_I2V_MODEL, prompt="x", duration=5)
    with pytest.raises(ProviderError) as exc:
        await provider.submit(req)
    assert exc.value.kind == "credits"


def test_h3_and_ltx_and_wan_bodies():
    h3 = next(s for s in FAL_MODELS if s.id == DEFAULT_I2V_MODEL)
    body = build_fal_body(
        h3,
        GenerateRequest(
            provider="fal",
            model=h3.id,
            prompt="walk",
            duration=5,
            resolution="1080p",
            first_frame="https://example.invalid/a.png",
            last_frame="https://example.invalid/b.png",
        ),
    )
    assert body["image_url"].endswith("a.png")
    assert body["end_image_url"].endswith("b.png")
    assert body["resolution"] == "1080P"
    assert body["prompt_expansion_mode"] == "disabled"

    ltx = next(s for s in FAL_MODELS if s.family == "ltx")
    with pytest.raises(ValidationFailed):
        build_fal_body(ltx, GenerateRequest(provider="fal", model=ltx.id, prompt="walk", duration=5))
    ltx_body = build_fal_body(
        ltx,
        GenerateRequest(
            provider="fal",
            model=ltx.id,
            prompt="walk",
            duration=5,
            first_frame="https://example.invalid/a.png",
        ),
    )
    assert ltx_body["image_url"]
    assert ltx_body["num_frames"] == 121

    wan = next(s for s in FAL_MODELS if "fast-wan" in s.id)
    wan_body = build_fal_body(
        wan,
        GenerateRequest(provider="fal", model=wan.id, prompt="walk", duration=5, resolution="1080p", aspect_ratio="9:16"),
    )
    assert "image_url" not in wan_body
    assert wan_body["resolution"] == "720p"
    assert wan_body["num_frames"] == 120
    assert wan_body["aspect_ratio"] == "9:16"


def test_redact_fal_key_header():
    text = redact_text(f"Authorization: Key {FAL_KEY}")
    assert FAL_KEY not in text
    assert "[redacted]" in text


@pytest.mark.asyncio
async def test_bench_i2v_writes_csv(runtime, fake_provider, tmp_path):
    still = tmp_path / "still.png"
    still.write_bytes(TINY_PNG)
    dest = tmp_path / "bench.csv"
    rows = await run_bench_i2v(
        runtime,
        image=str(still),
        runs=2,
        models=["fake/demo"],
        provider="fake",
        duration=4,
        resolution="720p",
        out=dest,
        wait_timeout=5,
    )
    assert dest.is_file()
    assert len(rows) == 2
    assert all(row["status"] == "completed" for row in rows)
    assert all(row["output_path"] for row in rows)
    with dest.open(encoding="utf-8") as handle:
        loaded = list(csv.DictReader(handle))
    assert [row["run"] for row in loaded] == ["1", "2"]
    assert fake_provider.submitted[0].first_frame.startswith("data:image")
    gallery = runtime.gallery.list(kind="video")
    assert gallery


def test_cli_help_lists_bench(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "bench-i2v" in out


def test_catalog_i2v_ids():
    ids = catalog_i2v_ids()
    assert DEFAULT_I2V_MODEL in ids
    assert all("text-to-video" not in item or "image-to-video" in item for item in ids)
    assert "fal-ai/ltxv-13b-098-distilled/image-to-video" in ids


def test_registry_includes_fal(tmp_path, monkeypatch):
    rt = _runtime(tmp_path, monkeypatch)
    assert "fal" in rt.registry.ids()
    info = rt.registry.get("fal").public_info()
    assert info["kind"] == "fal"
    assert info["has_key"] is True
