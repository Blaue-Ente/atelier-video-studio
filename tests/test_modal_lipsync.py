"""Own lip-sync server on Modal (InfiniteTalk): catalog entry, price, budget ledger and the HTTP contract."""

from __future__ import annotations

import base64
import json
import wave

import httpx
import pytest

from app import modal_budget
from app.errors import ProviderError

MODEL_ID = "modal/infinitetalk"
BASE = "https://example--lipsync-api.us-east.modal.run"


def _wav(path, seconds=2.0):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * int(16000 * seconds))
    return path


def test_modal_lipsync_is_in_the_catalog_only_with_its_key(runtime):
    from app.musicvideo.lipsync import catalog

    def entry(**kw):
        return next(m for m in catalog(runtime.paths, gpu_gb=4.0, **kw) if m["id"] == MODEL_ID)

    off = entry(has_fal_key=True, has_modal_lipsync_key=False)
    assert not off["available"] and "modal-lipsync" in off["why_not"]
    on = entry(has_fal_key=False, has_modal_lipsync_key=True)
    assert on["available"] and on["why_not"] is None
    assert on["provider"] == "modal" and on["input"] == "any"


def test_modal_lipsync_price_adds_one_cold_start_per_clip():
    from app.musicvideo.lipsync import CATALOG, lipsync_total

    model = next(m for m in CATALOG if m.id == MODEL_ID)
    assert model.cost(5) == pytest.approx(5 * model.price)
    assert lipsync_total(model, [5, 5]) == pytest.approx(10 * model.price + model.startup_usd)
    assert lipsync_total(model, []) == 0
    fal = next(m for m in CATALOG if m.provider == "fal")
    assert lipsync_total(fal, [5, 5]) == pytest.approx(2 * fal.cost(5))


def test_ledger_knows_the_lipsync_server():
    assert modal_budget.server_for(BASE + "/v1/lipsync/generate") == "lipsync"
    assert "lipsync" in modal_budget.SERVERS


def _server(calls, final="completed"):
    states = iter(["queued", "running", final])

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers["Authorization"] == "Bearer test-key-not-real"
        path = request.url.path
        if path == "/v1/lipsync/generate":
            return httpx.Response(200, json={"job_id": "j1", "status": "queued"})
        if path == "/v1/lipsync/jobs/j1":
            state = next(states)
            body = {"status": state, "progress": 0.5, "video_url": None, "error": None, "gpu_seconds": 0}
            if state == "completed":
                body["video_url"] = "/v1/lipsync/files/j1.mp4"
            if state == "failed":
                body["error"] = "no face found"
            return httpx.Response(200, json=body)
        if path == "/v1/lipsync/files/j1.mp4":
            return httpx.Response(200, content=b"mp4-bytes")
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _ledger():
    return json.loads(modal_budget._ledger_path().read_text(encoding="utf-8"))


async def test_modal_lipsync_sends_the_picture_and_voice_and_downloads_the_clip(tmp_path):
    from app.musicvideo.lipsync import CATALOG, ModalLipsync

    model = next(m for m in CATALOG if m.id == MODEL_ID)
    face = tmp_path / "face.jpg"
    face.write_bytes(b"jpeg")
    voice = _wav(tmp_path / "voice.wav", 3.0)
    calls: list[httpx.Request] = []
    runner = ModalLipsync("test-key-not-real", base_url=BASE, aspect="9:16", transport=_server(calls), poll_seconds=0)
    out = await runner.run(model, face, voice, tmp_path / "out" / "lipsync.mp4")
    assert out.read_bytes() == b"mp4-bytes"
    body = json.loads(calls[0].content)
    assert base64.b64decode(body["image_base64"]) == b"jpeg" and "video_base64" not in body
    assert base64.b64decode(body["audio_base64"]) == voice.read_bytes()
    assert body["aspect"] == "9:16" and body["resolution"] == "480p" and body["fps"] == 25
    assert body["with_audio"] is False
    jobs = [e for e in _ledger() if e.get("server") == "lipsync"]
    assert len(jobs) == 1 and jobs[0]["end"] and jobs[0]["app"] == "atelier"


async def test_modal_lipsync_sends_a_video_face_as_video(tmp_path):
    from app.musicvideo.lipsync import CATALOG, ModalLipsync

    model = next(m for m in CATALOG if m.id == MODEL_ID)
    face = tmp_path / "face.mp4"
    face.write_bytes(b"mp4")
    calls: list[httpx.Request] = []
    runner = ModalLipsync("test-key-not-real", base_url=BASE, aspect="16:9", transport=_server(calls), poll_seconds=0)
    await runner.run(model, face, _wav(tmp_path / "voice.wav"), tmp_path / "lipsync.mp4")
    body = json.loads(calls[0].content)
    assert base64.b64decode(body["video_base64"]) == b"mp4" and "image_base64" not in body
    assert body["aspect"] == "16:9"


async def test_failed_modal_job_raises_and_closes_the_ledger_entry(tmp_path):
    from app.musicvideo.lipsync import CATALOG, ModalLipsync

    model = next(m for m in CATALOG if m.id == MODEL_ID)
    face = tmp_path / "face.jpg"
    face.write_bytes(b"jpeg")
    runner = ModalLipsync("test-key-not-real", base_url=BASE, aspect="9:16", transport=_server([], "failed"),
                          poll_seconds=0)
    with pytest.raises(ProviderError, match="no face found"):
        await runner.run(model, face, _wav(tmp_path / "voice.wav"), tmp_path / "lipsync.mp4")
    assert all(e["end"] for e in _ledger() if e.get("server") == "lipsync")


async def test_modal_lipsync_respects_the_monthly_limit_before_any_request(tmp_path, monkeypatch):
    from app.musicvideo.lipsync import CATALOG, ModalLipsync

    monkeypatch.setenv("MODAL_MONTHLY_BUDGET_USD", "0.001")
    model = next(m for m in CATALOG if m.id == MODEL_ID)
    face = tmp_path / "face.jpg"
    face.write_bytes(b"jpeg")
    calls: list[httpx.Request] = []
    runner = ModalLipsync("test-key-not-real", base_url=BASE, aspect="9:16", transport=_server(calls), poll_seconds=0)
    with pytest.raises(ProviderError, match="лимит"):
        await runner.run(model, face, _wav(tmp_path / "voice.wav"), tmp_path / "lipsync.mp4")
    assert calls == []


def test_modal_lipsync_needs_its_key():
    from app.musicvideo.lipsync import ModalLipsync

    with pytest.raises(ProviderError):
        ModalLipsync("", base_url=BASE, aspect="9:16")


def test_service_picks_the_runner_by_provider(runtime, monkeypatch):
    from app.musicvideo.lipsync import CATALOG, FalLipsync, ModalLipsync
    from app.musicvideo.service import MusicVideoService

    monkeypatch.setenv("MODAL_LIPSYNC_BASE_URL", BASE)
    runtime.secrets.set("fal", "test-key-not-real")
    runtime.secrets.set("modal-lipsync", "test-key-not-real")
    service = MusicVideoService(runtime)
    modal = next(m for m in CATALOG if m.id == MODEL_ID)
    fal = next(m for m in CATALOG if m.provider == "fal")
    runner = service._lipsync_runner_for(modal, "9:16")
    assert isinstance(runner, ModalLipsync) and runner.base_url == BASE and runner.aspect == "9:16"
    assert isinstance(service._lipsync_runner_for(fal, "9:16"), FalLipsync)
    service.lipsync_runner = object()
    assert service._lipsync_runner_for(modal, "9:16") is service.lipsync_runner
