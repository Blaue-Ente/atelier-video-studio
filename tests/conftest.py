from __future__ import annotations

from pathlib import Path

import pytest

from subprocess import CompletedProcess

from app.runtime import build_runtime
from app.tts.base import TTSResult
from app.tts.timestamps import estimate_duration, estimate_word_times
from app.wavutil import wav_duration, write_tone_wav
from app.schemas import (
    CancelResult,
    CostEstimate,
    ImageBytes,
    ImageGenerateResult,
    ImageModel,
    PollResult,
    SubmitResult,
    VideoModel,
)
from app.cost import estimate_image_cost as sku_image_estimate
from app.server import create_app
from app.cost import estimate_cost as sku_estimate
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _publish_into_tmp(tmp_path, monkeypatch):
    """Publish folders go to a temp dir in tests, never to the user's real Videos\Atelier."""
    monkeypatch.setenv("ATELIER_PUBLISH_DIR", str(tmp_path / "publish"))


@pytest.fixture(autouse=True)
def _isolated_modal_budget(tmp_path, monkeypatch):
    """The Modal spending ledger shared with MeloForge is real data: tests use their own."""
    monkeypatch.setenv("MODAL_BUDGET_LEDGER", str(tmp_path / "modal-ledger.json"))
    monkeypatch.delenv("MODAL_MONTHLY_BUDGET_USD", raising=False)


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


TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class FakeImageProvider:
    id = "fake-image"
    display_name = "Fake Image"
    docs_url = "https://example.invalid/images"
    unverified = False

    def __init__(self) -> None:
        self.submitted: list = []
        self.model = ImageModel(
            id="fake/image",
            name="Fake Image",
            provider="fake-image",
            supported_aspect_ratios=["1:1", "16:9", "9:16"],
            supported_sizes=["1024x1024"],
            max_n=4,
            negative_prompt=True,
            seed=True,
            input_images=True,
            extra={"pricing": {"image": "0.02"}},
            source="live",
        )

    def has_key(self) -> bool:
        return True

    def public_info(self) -> dict:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "docs_url": self.docs_url,
            "unverified": False,
            "kind": "fake_image",
            "modality": "image",
            "has_key": True,
        }

    async def list_models(self, *, force_refresh: bool = False) -> list[ImageModel]:
        return [self.model]

    async def get_model(self, model_id: str, *, force_refresh: bool = False) -> ImageModel | None:
        return self.model if model_id == self.model.id else None

    def estimate_cost(self, model: ImageModel, request) -> CostEstimate:
        return sku_image_estimate(model, request)

    async def generate(self, request) -> ImageGenerateResult:
        self.submitted.append(request)
        images = [
            ImageBytes(data=TINY_PNG, mime="image/png", seed=request.seed)
            for _ in range(max(1, int(request.n or 1)))
        ]
        return ImageGenerateResult(images=images, cost_usd=0.02 * len(images), raw={"ok": True})


@pytest.fixture
def fake_provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def fake_image_provider() -> FakeImageProvider:
    return FakeImageProvider()


@pytest.fixture
def runtime(tmp_path, monkeypatch, fake_provider, fake_image_provider):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    for name in (
        "OPENROUTER_API_KEY",
        "NOVITA_API_KEY",
        "NVIDIA_API_KEY",
        "FAL_KEY",
        "FAL_API_KEY",
        "REPLICATE_API_TOKEN",
        "ELEVENLABS_API_KEY",
        "VIBEVOICE_URL",
        "PIPER_VOICE",
    ):
        monkeypatch.delenv(name, raising=False)
    rt = build_runtime(
        extra_providers=[fake_provider],
        extra_image_providers=[fake_image_provider],
        skip_disk_providers=True,
        include_openrouter=False,
        include_fal=False,
        load_env=False,
    )
    rt.secrets.set("fake", "test-key-not-real")
    rt.secrets.set("fake-image", "test-key-not-real")
    rt.settings.update({"poll_interval_seconds": 0.05, "poll_max_interval_seconds": 0.1, "job_timeout_seconds": 30})
    return rt


@pytest.fixture
def client(runtime):
    app = create_app(runtime=runtime, start_worker=False)
    with TestClient(app) as test_client:
        yield test_client


class FakeTTS:
    id = "kokoro"
    display_name = "Fake Kokoro"
    docs_url = "https://example.invalid/kokoro"
    unverified = False

    def __init__(self) -> None:
        self.calls: list[str] = []

    def installed(self) -> bool:
        return True

    def has_key(self) -> bool:
        return True

    def voices(self) -> list[dict[str, str]]:
        return [{"id": "am_fenrir", "name": "Fenrir"}, {"id": "bm_george", "name": "George"}]

    def install_hint(self) -> dict[str, str]:
        return {"linux": "n/a", "windows": "n/a", "macos": "n/a"}

    def public_info(self) -> dict:
        from app.tts.common import engine_public_info

        return engine_public_info(self, kind="fake_tts", extra={"default": True})

    def synthesize(self, text: str, *, voice: str | None, dest: Path) -> TTSResult:
        dest.parent.mkdir(parents=True, exist_ok=True)
        duration = estimate_duration(text)
        write_tone_wav(dest, duration)
        actual = wav_duration(dest)
        self.calls.append(text)
        return TTSResult(
            path=dest,
            duration=actual,
            timestamps=estimate_word_times(text, actual),
            extra={"voice": voice or "am_fenrir", "speed": 1.0},
        )


class FakeFfmpegRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv, **_kwargs):
        argv = list(argv)
        self.calls.append(argv)
        if argv and "ffprobe" in str(argv[0]):
            return CompletedProcess(argv, 0, stdout='{"format":{"duration":"5.0"}}', stderr="")
        dest = Path(argv[-1])
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.suffix.lower() in {".wav", ".mp3"}:
            write_tone_wav(dest, 1.0)
        else:
            dest.write_bytes(b"fake-mp4-bytes")
        return CompletedProcess(argv, 0, stdout="", stderr="")


async def _fake_polish(script: str, model: str) -> dict:
    return {
        "title": "Night Shift — Episode 12",
        "description": "EJ Bailey waits in the rain. A 12-minute alley episode.",
        "scenes": [
            {"title": "Alley", "text": "Rain needles the brick.", "shot_prompt": "wet neon alley, night, 16:9"},
            {"title": "Radio", "text": "The dispatch clicks twice.", "shot_prompt": "close-up radio, cyan practicals"},
        ],
        "model": model,
        "script_preview": script[:40],
    }


@pytest.fixture
def fake_tts() -> FakeTTS:
    return FakeTTS()


@pytest.fixture
def fake_ffmpeg() -> FakeFfmpegRunner:
    return FakeFfmpegRunner()


@pytest.fixture
def montage_runtime(tmp_path, monkeypatch, fake_provider, fake_image_provider, fake_tts, fake_ffmpeg):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    for name in (
        "OPENROUTER_API_KEY",
        "NOVITA_API_KEY",
        "NVIDIA_API_KEY",
        "FAL_KEY",
        "FAL_API_KEY",
        "REPLICATE_API_TOKEN",
        "ELEVENLABS_API_KEY",
        "VIBEVOICE_URL",
        "PIPER_VOICE",
    ):
        monkeypatch.delenv(name, raising=False)
    rt = build_runtime(
        extra_providers=[fake_provider],
        extra_image_providers=[fake_image_provider],
        extra_tts=[fake_tts],
        ffmpeg_runner=fake_ffmpeg,
        polish_fn=_fake_polish,
        skip_disk_providers=True,
        include_openrouter=False,
        include_fal=False,
        load_env=False,
    )
    rt.secrets.set("fake", "test-key-not-real")
    rt.secrets.set("fake-image", "test-key-not-real")
    rt.settings.update({"poll_interval_seconds": 0.05, "poll_max_interval_seconds": 0.1, "job_timeout_seconds": 30})
    return rt


@pytest.fixture
def montage_client(montage_runtime):
    app = create_app(runtime=montage_runtime, start_worker=False)
    with TestClient(app) as test_client:
        yield test_client
