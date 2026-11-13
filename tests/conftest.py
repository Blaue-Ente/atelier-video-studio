from __future__ import annotations

from pathlib import Path

import pytest

from app.runtime import build_runtime
from app.schemas import CancelResult, CostEstimate, PollResult, SubmitResult, VideoModel
from app.server import create_app
from app.cost import estimate_cost as sku_estimate
from fastapi.testclient import TestClient


class FakeProvider:
    id = "fake"
    display_name = "Fake"
    docs_url = "https://example.invalid"
    unverified = False

    def __init__(self) -> None:
        self.submitted: list = []
        self.polls = 0
        self.cancelled: list[str] = []
        self.fail_submit: str | None = None
        self.model = VideoModel(
            id="fake/demo",
            name="Fake Demo",
            provider="fake",
            supported_durations=[4, 5, 8],
            supported_resolutions=["720p", "1080p"],
            supported_aspect_ratios=["16:9", "9:16"],
            supported_sizes=["1280x720"],
            supported_frame_images=["first_frame", "last_frame"],
            pricing_skus={"per-video-second-720p": "0.10", "per-video-second-1080p": "0.20"},
            generate_audio=True,
            seed=True,
            source="live",
        )

    def has_key(self) -> bool:
        return True

    def supports_cancel(self) -> bool:
        return True

    def public_info(self) -> dict:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "docs_url": self.docs_url,
            "unverified": False,
            "kind": "fake",
            "has_key": True,
            "supports_cancel": True,
        }

    async def list_models(self, *, force_refresh: bool = False) -> list[VideoModel]:
        return [self.model]

    async def get_model(self, model_id: str, *, force_refresh: bool = False) -> VideoModel | None:
        return self.model if model_id == self.model.id else None

    def estimate_cost(self, model: VideoModel, request) -> CostEstimate:
        return sku_estimate(model, request)

    async def submit(self, request) -> SubmitResult:
        if self.fail_submit:
            raise RuntimeError(self.fail_submit)
        self.submitted.append(request)
        return SubmitResult(remote_id="remote-1", status="pending", polling_url="https://example.invalid/jobs/remote-1")

    async def poll(self, *, remote_id: str, polling_url: str | None) -> PollResult:
        self.polls += 1
        if self.polls < 2:
            return PollResult(status="in_progress", progress=40)
        return PollResult(
            status="completed",
            unsigned_urls=["https://example.invalid/video.mp4"],
            cost_usd=0.4,
        )

    async def download(self, *, remote_id: str, polling_url: str | None, dest: Path, urls=None) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"fake-mp4-bytes")
        return dest

    async def cancel(self, *, remote_id: str, polling_url: str | None) -> CancelResult:
        self.cancelled.append(remote_id)
        return CancelResult(ok=True, supported=True, status="cancelled", message="cancelled")


@pytest.fixture
def fake_provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def runtime(tmp_path, monkeypatch, fake_provider):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    for name in (
        "OPENROUTER_API_KEY",
        "NOVITA_API_KEY",
        "NVIDIA_API_KEY",
        "FAL_KEY",
        "REPLICATE_API_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    rt = build_runtime(
        extra_providers=[fake_provider],
        skip_disk_providers=True,
        include_openrouter=False,
        load_env=False,
    )
    rt.secrets.set("fake", "test-key-not-real")
    rt.settings.update({"poll_interval_seconds": 0.05, "poll_max_interval_seconds": 0.1, "job_timeout_seconds": 30})
    return rt


@pytest.fixture
def client(runtime):
    app = create_app(runtime=runtime, start_worker=False)
    with TestClient(app) as test_client:
        yield test_client
