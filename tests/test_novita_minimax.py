"""Novita MiniMax H3 adapter (config/providers/novita.yaml): text and first-frame bodies, price, backup route."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml

from app.providers.generic_http import GenericHttpProvider
from app.providers.mapping import interpolate, omit_empty
from app.runtime import build_runtime
from app.schemas import GenerateRequest

FRAME = "data:image/png;base64,iVBORw0KGgo="


def _spec() -> dict:
    return yaml.safe_load(Path("config/providers/novita.yaml").read_text(encoding="utf-8"))


def test_when_drops_the_item_without_its_variable():
    template = {"content": [{"type": "text", "text": "$prompt"}, {"$when": "first_frame", "type": "image_url",
                                                                  "image_url": {"url": "$first_frame"}}]}
    assert omit_empty(interpolate(template, {"prompt": "p"})) == {"content": [{"type": "text", "text": "p"}]}
    kept = omit_empty(interpolate(template, {"prompt": "p", "first_frame": FRAME}))
    assert kept["content"][1] == {"type": "image_url", "image_url": {"url": FRAME}}


@pytest.fixture
def provider_and_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.delenv("NOVITA_API_KEY", raising=False)
    rt = build_runtime(skip_disk_providers=True, include_openrouter=False, include_fal=False, load_env=False)
    rt.secrets.set("novita", "novita-test-key")
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v3/minimax-en/v2/video_generation":
            calls.append(json.loads(request.content))
            return httpx.Response(200, json={"task_id": "t1", "status": "queued"})
        return httpx.Response(500, json={"error": "unexpected"})

    provider = GenericHttpProvider(_spec(), rt.secrets, rt.paths.cache_dir, transport=httpx.MockTransport(handler))
    return provider, calls


@pytest.mark.asyncio
async def test_text_to_video_body_has_no_image_and_a_default_resolution(provider_and_calls):
    provider, calls = provider_and_calls
    await provider.submit(GenerateRequest(provider="novita", model="MiniMax-H3-Max", prompt="neon city",
                                          duration=6, aspect_ratio="9:16"))
    assert calls[0] == {"model": "MiniMax-H3-Max", "content": [{"type": "text", "text": "neon city"}],
                        "resolution": "768P", "duration": 6, "ratio": "9:16"}


@pytest.mark.asyncio
async def test_first_frame_goes_in_as_an_image_item(provider_and_calls):
    provider, calls = provider_and_calls
    await provider.submit(GenerateRequest(provider="novita", model="MiniMax-H3", prompt="slow push in",
                                          duration=5, aspect_ratio="16:9", first_frame=FRAME))
    content = calls[0]["content"]
    assert content[0] == {"type": "text", "text": "slow push in"}
    assert content[1] == {"type": "image_url", "image_url": {"url": FRAME}, "role": "first_frame"}
    assert len(content) == 2  # no empty last_frame item


@pytest.mark.asyncio
async def test_price_is_known_per_second_and_follows_resolution(provider_and_calls):
    provider, _ = provider_and_calls
    model = await provider.get_model("MiniMax-H3-Max")
    assert "first_frame" in model.supported_frame_images
    default = provider.estimate_cost(model, GenerateRequest(provider="novita", model=model.id, prompt="x", duration=5))
    assert default.known and default.amount_usd == pytest.approx(0.50)  # 768P default
    low = provider.estimate_cost(model, GenerateRequest(provider="novita", model=model.id, prompt="x", duration=5,
                                                        resolution="480P"))
    assert low.amount_usd == pytest.approx(0.30)


@pytest.mark.asyncio
async def test_musicvideo_routes_add_the_other_host_as_backup(tmp_path, monkeypatch):
    from app.musicvideo.service import MusicVideoService

    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.delenv("NOVITA_API_KEY", raising=False)
    rt = build_runtime(skip_disk_providers=True, include_openrouter=False, include_fal=True, load_env=False)
    rt.registry.register(GenericHttpProvider(_spec(), rt.secrets, rt.paths.cache_dir))
    service = MusicVideoService.__new__(MusicVideoService)
    service.rt = rt
    options = {"video_provider": "fal", "video_model": "minimax/h3-max-turbo/image-to-video", "video_fallback": None}
    assert await service._video_routes(options) == [("fal", options["video_model"])]  # Novita has no key yet
    rt.secrets.set("novita", "k")
    assert (await service._video_routes(options))[1] == ("novita", "MiniMax-H3-Max")
    assert await service._video_routes({**options, "video_fallback": []}) == [("fal", options["video_model"])]
    # H3 Max starts at 5 s: a 4 s shot asks for 5 s, a 20 s shot gets the longest (15 s).
    assert await service._route_seconds("novita", "MiniMax-H3-Max", 4) == 5
    assert await service._route_seconds("novita", "MiniMax-H3-Max", 20) == 15


class _FakeJobs:
    """prepare/submit stand-ins: fal refuses (empty balance), Novita takes the task."""

    def __init__(self, refuse: set[str]):
        self.refuse = refuse
        self.sent: list[dict] = []

    async def prepare_request(self, payload):
        from app.schemas import CostEstimate

        return None, None, CostEstimate(known=True, amount_usd=0.1 * payload["duration"])

    async def submit(self, payload):
        from app.errors import ProviderError

        if payload["provider"] in self.refuse:
            raise ProviderError("User is locked. Reason: Exhausted balance.", kind="provider")
        self.sent.append(payload)
        return type("Job", (), {"id": f"job-{len(self.sent)}"})()


@pytest.mark.asyncio
async def test_a_refused_shot_goes_to_the_backup_host_and_counts_its_price(tmp_path, monkeypatch):
    from app.musicvideo import service as mv
    from app.musicvideo.shots import Shot

    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.delenv("NOVITA_API_KEY", raising=False)
    monkeypatch.setattr(mv, "motion_prompt", lambda shot, script: "move")
    rt = build_runtime(skip_disk_providers=True, include_openrouter=False, include_fal=True, load_env=False)
    rt.registry.register(GenericHttpProvider(_spec(), rt.secrets, rt.paths.cache_dir))
    rt.secrets.set("novita", "k")
    service = mv.MusicVideoService.__new__(mv.MusicVideoService)
    service.rt = rt
    data = {"name": "t", "spent_usd": 0.0, "options": {"video_provider": "fal", "aspect": "16:9", "budget_usd": 5.0,
                                                       "video_model": "minimax/h3-max-turbo/image-to-video"}}
    shot = Shot(id="s1", section_id="c1", kind="chorus", start=0, end=4, bar_start=0, bar_end=2, energy=0.9,
                motion="video", asset_id="a1")
    jobs = _FakeJobs(refuse={"fal"})
    assert await service._submit_shot(data, shot, None, jobs, set())
    assert jobs.sent[0]["provider"] == "novita" and jobs.sent[0]["duration"] == 5  # H3 Max minimum
    assert shot.video_job_id == "job-1" and "novita" in shot.error and data["spent_usd"] == pytest.approx(0.5)

    # A host already known to refuse is skipped; with no host left the shot stays a moving still.
    still = Shot(id="s2", section_id="c1", kind="chorus", start=4, end=8, bar_start=2, bar_end=4, energy=0.9,
                 motion="video", asset_id="a1")
    assert not await service._submit_shot(data, still, None, _FakeJobs(refuse={"fal"}), {"novita"})
    assert still.motion == "still" and still.video_job_id is None
