from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.cost import estimate_cost as estimate_from_skus
from app.errors import MissingApiKey, ProviderError, ValidationFailed
from app.http_util import make_client, raise_for_status, read_json
from app.images import decode_data_url
from app.schemas import (
    CancelResult,
    CostEstimate,
    GenerateRequest,
    PollResult,
    SubmitResult,
    VideoModel,
)
from app.secrets import SecretStore

log = logging.getLogger("atelier.fal")

QUEUE_BASE = "https://queue.fal.run"
DEFAULT_I2V_MODEL = "minimax/h3-max-turbo/image-to-video"
DEFAULT_T2V_MODEL = "minimax/h3-max-turbo/text-to-video"

# Owner-approved Atelier estimate table. Overlay via data/manual_models.json.
H3_MAX_TURBO_PER_SECOND = "0.015"
H3_MAX_PER_SECOND = "0.03"

_STATUS_MAP = {
    "IN_QUEUE": "queued",
    "IN_PROGRESS": "in_progress",
    "COMPLETED": "completed",
    "FAILED": "failed",
    "ERROR": "failed",
    "CANCELLED": "cancelled",
    "CANCELED": "cancelled",
}


@dataclass(frozen=True)
class FalModelSpec:
    id: str
    name: str
    description: str
    family: str  # h3 | wan | ltx
    mode: str  # i2v | t2v
    pricing_skus: dict[str, str]
    supported_resolutions: tuple[str, ...]
    supported_aspect_ratios: tuple[str, ...]
    supported_frame_images: tuple[str, ...] = ()
    default: bool = False
    requires_image: bool = False
    fps: int = 24
    min_frames: int | None = None
    max_frames: int | None = None
    default_frames: int | None = None
    default_resolution: str | None = None


FAL_MODELS: tuple[FalModelSpec, ...] = (
    FalModelSpec(
        id=DEFAULT_I2V_MODEL,
        name="MiniMax H3 Max Turbo (image to video)",
        description=(
            "fal post-trained MiniMax H3 Turbo. First frame via image_url, optional last frame "
            "via end_image_url. Duration 1–15 s. Estimate $0.015/s."
        ),
        family="h3",
        mode="i2v",
        pricing_skus={"per-video-second": H3_MAX_TURBO_PER_SECOND},
        supported_resolutions=("480P", "480p", "768P", "768p", "720p", "1080P", "1080p"),
        supported_aspect_ratios=("21:9", "16:9", "4:3", "1:1", "3:4", "9:16"),
        supported_frame_images=("first_frame", "last_frame"),
        default=True,
        default_resolution="768P",
    ),
    FalModelSpec(
        id=DEFAULT_T2V_MODEL,
        name="MiniMax H3 Max Turbo (text to video)",
        description="Same Turbo stack without a still. Aspect ratio applies. Estimate $0.015/s.",
        family="h3",
        mode="t2v",
        pricing_skus={"per-video-second": H3_MAX_TURBO_PER_SECOND},
        supported_resolutions=("480P", "480p", "768P", "768p", "720p", "1080P", "1080p"),
        supported_aspect_ratios=("21:9", "16:9", "4:3", "1:1", "3:4", "9:16"),
        default_resolution="768P",
    ),
    FalModelSpec(
        id="minimax/h3-max/image-to-video",
        name="MiniMax H3 Max (image to video)",
        description="H3 Max i2v. Estimate $0.03/s.",
        family="h3",
        mode="i2v",
        pricing_skus={"per-video-second": H3_MAX_PER_SECOND},
        supported_resolutions=("480P", "480p", "768P", "768p", "720p", "1080P", "1080p"),
        supported_aspect_ratios=("21:9", "16:9", "4:3", "1:1", "3:4", "9:16"),
        supported_frame_images=("first_frame", "last_frame"),
        default_resolution="768P",
    ),
    FalModelSpec(
        id="minimax/h3-max/text-to-video",
        name="MiniMax H3 Max (text to video)",
        description="H3 Max t2v. Estimate $0.03/s.",
        family="h3",
        mode="t2v",
        pricing_skus={"per-video-second": H3_MAX_PER_SECOND},
        supported_resolutions=("480P", "480p", "768P", "768p", "720p", "1080P", "1080p"),
        supported_aspect_ratios=("21:9", "16:9", "4:3", "1:1", "3:4", "9:16"),
        default_resolution="768P",
    ),
    FalModelSpec(
        id="fal-ai/wan/v2.2-5b/text-to-video/fast-wan",
        name="Wan 2.2 5B Fast (text to video)",
        description="Up to ~5 s at 720p / 24 fps. Flat $0.025/video at 720p (580p $0.01875, 480p $0.0125).",
        family="wan",
        mode="t2v",
        pricing_skus={
            "generate-720p": "0.025",
            "generate-580p": "0.01875",
            "generate-480p": "0.0125",
        },
        supported_resolutions=("480p", "580p", "720p"),
        supported_aspect_ratios=("16:9", "9:16", "1:1"),
        fps=24,
        min_frames=17,
        max_frames=161,
        default_frames=81,
        default_resolution="720p",
    ),
    FalModelSpec(
        id="fal-ai/wan/v2.2-a14b/text-to-video/turbo",
        name="Wan 2.2 A14B Turbo (text to video)",
        description="Turbo t2v. Flat $0.10/video at 720p (580p $0.075, 480p $0.05).",
        family="wan",
        mode="t2v",
        pricing_skus={
            "generate-720p": "0.10",
            "generate-580p": "0.075",
            "generate-480p": "0.05",
        },
        supported_resolutions=("480p", "580p", "720p"),
        supported_aspect_ratios=("16:9", "9:16", "1:1"),
        default_resolution="720p",
    ),
    FalModelSpec(
        id="fal-ai/ltxv-13b-098-distilled/image-to-video",
        name="LTX-Video 13B 0.9.8 Distilled (image to video)",
        description="Distilled LTX i2v. Requires image_url. $0.02 per second at 24 fps.",
        family="ltx",
        mode="i2v",
        pricing_skus={"per-video-second": "0.02"},
        supported_resolutions=("480p", "720p", "768p", "1080p"),
        supported_aspect_ratios=("9:16", "1:1", "16:9", "auto"),
        supported_frame_images=("first_frame",),
        requires_image=True,
        fps=24,
        min_frames=9,
        max_frames=1441,
        default_frames=121,
        default_resolution="720p",
    ),
)


class FalProvider:
    id = "fal"
    display_name = "fal.ai"
    docs_url = "https://fal.ai/docs/documentation/model-apis/inference/queue"
    unverified = False

    def __init__(
        self,
        secrets: SecretStore,
        cache_dir: Path | None = None,
        *,
        queue_base: str = QUEUE_BASE,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.secrets = secrets
        self.cache_dir = cache_dir
        self.queue_base = queue_base.rstrip("/")
        self._transport = transport
        self._models = [_video_model(spec) for spec in FAL_MODELS]

    def has_key(self) -> bool:
        return bool(self.secrets.get(self.id))

    def supports_cancel(self) -> bool:
        return True

    def public_info(self) -> dict:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "docs_url": self.docs_url,
            "unverified": self.unverified,
            "kind": "fal",
            "has_key": self.has_key(),
            "supports_cancel": True,
            "default_i2v_model": DEFAULT_I2V_MODEL,
            "default_t2v_model": DEFAULT_T2V_MODEL,
            "cancel_note": "PUT {status_url without /status}/cancel on the fal queue.",
        }

    def _headers(self) -> dict[str, str]:
        key = self.secrets.get(self.id)
        if not key:
            raise MissingApiKey(self.id)
        return {
            "Authorization": f"Key {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _client(self, *, auth: bool = True) -> httpx.AsyncClient:
        headers = self._headers() if auth else {"Accept": "application/json"}
        return make_client(
            timeout=90.0,
            headers=headers,
            transport=self._transport,
            base_url=self.queue_base if auth else "",
        )

    async def list_models(self, *, force_refresh: bool = False) -> list[VideoModel]:
        return list(self._models)

    async def get_model(self, model_id: str, *, force_refresh: bool = False) -> VideoModel | None:
        for model in self._models:
            if model.id == model_id:
                return model
        return None

    def estimate_cost(self, model: VideoModel, request: GenerateRequest) -> CostEstimate:
        return estimate_from_skus(model, request)

    async def submit(self, request: GenerateRequest) -> SubmitResult:
        spec = _spec_for(request.model)
        body = build_fal_body(spec, request)
        path = f"/{spec.id}"
        log.info("fal submit model=%s", spec.id)
        async with self._client() as client:
            response = await client.post(path, json=body)
            raise_for_status(response)
            data = await read_json(response)
        remote_id = str(data.get("request_id") or data.get("requestId") or "")
        if not remote_id:
            raise ProviderError("fal submit response had no request_id.", kind="provider")
        status_url = data.get("status_url") or _fallback_status_url(self.queue_base, spec.id, remote_id)
        return SubmitResult(
            remote_id=remote_id,
            status="pending",
            polling_url=str(status_url) if status_url else None,
            raw=data,
        )

    async def poll(self, *, remote_id: str, polling_url: str | None) -> PollResult:
        status_url = polling_url or _fallback_status_url(self.queue_base, "", remote_id)
        if not status_url:
            raise ProviderError("fal poll needs a status URL.", kind="provider")
        async with self._client() as client:
            response = await client.get(status_url)
            raise_for_status(response)
            data = await read_json(response)
        raw_status = str(data.get("status") or "IN_QUEUE")
        mapped = _STATUS_MAP.get(raw_status.upper(), "pending")
        error = _fal_error(data)
        if mapped == "completed" and error:
            mapped = "failed"
        urls: list[str] = []
        cost = None
        if mapped == "completed":
            result_url = data.get("response_url") or _result_url_from_status(status_url)
            result = await self._fetch_result(result_url)
            data = {**data, "result": result}
            urls = extract_video_urls(result)
            cost = _cost_from_result(result)
        progress = _progress_for(raw_status, data)
        return PollResult(
            status=mapped,
            unsigned_urls=urls,
            content_url=urls[0] if urls else None,
            cost_usd=cost,
            error=error,
            progress=progress,
            raw=data,
        )

    async def download(
        self,
        *,
        remote_id: str,
        polling_url: str | None,
        dest: Path,
        urls: list[str] | None = None,
    ) -> Path:
        candidates = [u for u in (urls or []) if u]
        if not candidates:
            result_url = _result_url_from_status(polling_url) if polling_url else None
            if result_url:
                result = await self._fetch_result(result_url)
                candidates = extract_video_urls(result)
        if not candidates:
            raise ProviderError("fal did not return a video URL to download.", kind="provider")
        dest.parent.mkdir(parents=True, exist_ok=True)
        last_error: Exception | None = None
        for url in candidates:
            try:
                if url.startswith("data:"):
                    payload, _mime = decode_data_url(url)
                    dest.write_bytes(payload)
                else:
                    await self._stream_url(url, dest)
                if dest.stat().st_size == 0:
                    raise ProviderError("Downloaded video was empty.", kind="provider")
                return dest
            except Exception as exc:  # noqa: BLE001 — try the next URL
                last_error = exc
                continue
        raise last_error or ProviderError("Could not download fal video.", kind="provider")

    async def cancel(self, *, remote_id: str, polling_url: str | None) -> CancelResult:
        cancel_url = _cancel_url_from_status(polling_url) if polling_url else None
        if not cancel_url and remote_id:
            cancel_url = f"{self.queue_base}/requests/{remote_id}/cancel"
        if not cancel_url:
            return CancelResult(ok=False, supported=True, message="No fal cancel URL.")
        async with self._client() as client:
            response = await client.put(cancel_url)
        if response.status_code in (404, 405, 501):
            return CancelResult(
                ok=False,
                supported=False,
                message=f"fal cancel returned HTTP {response.status_code}.",
            )
        if response.status_code == 400:
            return CancelResult(
                ok=False,
                supported=True,
                status="completed",
                message="fal request already finished.",
            )
        raise_for_status(response)
        status = "cancelled"
        try:
            data = await read_json(response)
            raw = str(data.get("status") or "")
            if raw.upper() == "CANCELLATION_REQUESTED":
                status = "cancelled"
            elif raw.upper() == "OK":
                status = "cancelled"
        except ProviderError:
            data = {}
        return CancelResult(ok=True, supported=True, status=status, message="Cancel requested.")

    async def _fetch_result(self, result_url: str | None) -> dict[str, Any]:
        if not result_url:
            return {}
        async with self._client() as client:
            response = await client.get(result_url)
            raise_for_status(response)
            return await read_json(response)

    async def _stream_url(self, url: str, dest: Path) -> None:
        auth = _url_needs_fal_auth(url)
        async with self._client(auth=auth) as client:
            async with client.stream("GET", url) as response:
                raise_for_status(response)
                with dest.open("wb") as handle:
                    async for chunk in response.aiter_bytes():
                        handle.write(chunk)


def catalog_i2v_ids() -> list[str]:
    return [spec.id for spec in FAL_MODELS if spec.mode == "i2v"]


def build_fal_body(spec: FalModelSpec, request: GenerateRequest) -> dict[str, Any]:
    if spec.requires_image and not request.first_frame:
        raise ValidationFailed(f"{spec.id} needs a first frame (image_url).")
    body: dict[str, Any] = {}
    prompt = (request.prompt or "").strip()
    if prompt:
        body["prompt"] = prompt
    if spec.family == "h3":
        body["prompt_expansion_mode"] = "disabled"
        if request.duration is not None:
            body["duration"] = float(request.duration)
        mapped = _h3_resolution(request.resolution)
        if mapped:
            body["resolution"] = mapped
        if spec.mode == "t2v" and request.aspect_ratio:
            body["aspect_ratio"] = request.aspect_ratio
        if request.first_frame:
            body["image_url"] = request.first_frame
        if request.last_frame:
            body["end_image_url"] = request.last_frame
    elif spec.family == "wan":
        if request.duration is not None and spec.min_frames is not None:
            body["num_frames"] = _frames_for(spec, request.duration)
        mapped = _wan_resolution(request.resolution)
        if mapped:
            body["resolution"] = mapped
        if request.aspect_ratio:
            body["aspect_ratio"] = request.aspect_ratio
    elif spec.family == "ltx":
        if request.first_frame:
            body["image_url"] = request.first_frame
        if request.duration is not None:
            body["num_frames"] = _frames_for(spec, request.duration)
        mapped = _ltx_resolution(request.resolution)
        if mapped:
            body["resolution"] = mapped
        if request.aspect_ratio:
            body["aspect_ratio"] = request.aspect_ratio
    if request.seed is not None:
        body["seed"] = int(request.seed)
    if request.provider_options:
        for key, value in request.provider_options.items():
            if value is None or key in {"model", "provider"}:
                continue
            body[key] = value
    return body


def extract_video_urls(data: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    video = data.get("video")
    _collect_file(video, urls)
    output = data.get("output")
    if isinstance(output, dict):
        _collect_file(output.get("video"), urls)
    nested = data.get("result")
    if isinstance(nested, dict):
        for extra in extract_video_urls(nested):
            if extra not in urls:
                urls.append(extra)
    return urls


def _collect_file(value: Any, urls: list[str]) -> None:
    if isinstance(value, str) and value.strip():
        urls.append(value.strip())
    elif isinstance(value, dict):
        for key in ("url", "file_url", "video_url"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                urls.append(item.strip())
                return


def _video_model(spec: FalModelSpec) -> VideoModel:
    return VideoModel(
        id=spec.id,
        name=spec.name,
        provider="fal",
        description=spec.description,
        supported_resolutions=list(spec.supported_resolutions),
        supported_aspect_ratios=list(spec.supported_aspect_ratios),
        supported_frame_images=list(spec.supported_frame_images),
        pricing_skus=dict(spec.pricing_skus),
        seed=True,
        source="live",
        extra={
            "family": spec.family,
            "mode": spec.mode,
            "requires_image": spec.requires_image,
            "default": spec.default,
            "docs": f"https://fal.ai/models/{spec.id}",
            "queue_app": queue_app_id(spec.id),
        },
    )


def _spec_for(model_id: str) -> FalModelSpec:
    for spec in FAL_MODELS:
        if spec.id == model_id:
            return spec
    raise ValidationFailed(f"Unknown fal model '{model_id}'.")


def queue_app_id(model_id: str) -> str:
    parts = [p for p in model_id.strip("/").split("/") if p]
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    return model_id


def _fallback_status_url(base: str, model_id: str, remote_id: str) -> str | None:
    if not remote_id:
        return None
    app = queue_app_id(model_id) if model_id else ""
    if app:
        return f"{base}/{app}/requests/{remote_id}/status"
    return f"{base}/requests/{remote_id}/status"


def _result_url_from_status(status_url: str | None) -> str | None:
    if not status_url:
        return None
    text = status_url.split("?", 1)[0]
    if text.endswith("/status"):
        return text[: -len("/status")]
    return text


def _cancel_url_from_status(status_url: str | None) -> str | None:
    result = _result_url_from_status(status_url)
    if not result:
        return None
    return result.rstrip("/") + "/cancel"


def _url_needs_fal_auth(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return host.endswith("fal.run") or host == "queue.fal.run"


def _fal_error(data: dict[str, Any]) -> str | None:
    err = data.get("error")
    if isinstance(err, dict):
        msg = err.get("message") or err.get("detail") or err.get("type")
        return str(msg) if msg else None
    if isinstance(err, str) and err.strip():
        return err.strip()
    extra = data.get("error_type")
    if extra:
        return str(extra)
    return None


def _cost_from_result(result: dict[str, Any]) -> float | None:
    for key in ("cost", "cost_usd"):
        value = result.get(key)
        try:
            if value is not None:
                return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _progress_for(raw_status: str, data: dict[str, Any]) -> float | None:
    status = raw_status.upper()
    if status == "IN_QUEUE":
        pos = data.get("queue_position")
        try:
            return max(1.0, 15.0 / (float(pos) + 1.0))
        except (TypeError, ValueError):
            return 5.0
    if status == "IN_PROGRESS":
        return 55.0
    if status == "COMPLETED":
        return 100.0
    return None


def _frames_for(spec: FalModelSpec, duration: int) -> int:
    fps = spec.fps or 24
    frames = int(round(float(duration) * fps))
    if spec.default_frames and duration == 5 and spec.family == "ltx":
        frames = spec.default_frames
    if spec.min_frames is not None:
        frames = max(spec.min_frames, frames)
    if spec.max_frames is not None:
        frames = min(spec.max_frames, frames)
    return frames


def _h3_resolution(value: str | None) -> str | None:
    if not value:
        return None
    token = value.strip().lower().replace(" ", "")
    if token in {"480", "480p"}:
        return "480P"
    if token in {"720", "720p", "768", "768p"}:
        return "768P"
    if token in {"1080", "1080p"}:
        return "1080P"
    upper = value.strip().upper()
    if upper in {"480P", "768P", "1080P"}:
        return upper
    return value


def _wan_resolution(value: str | None) -> str | None:
    if not value:
        return None
    token = value.strip().lower()
    if token in {"480", "480p"}:
        return "480p"
    if token in {"580", "580p"}:
        return "580p"
    if token in {"720", "720p", "768p", "1080p", "1080"}:
        return "720p"
    return token


def _ltx_resolution(value: str | None) -> str | None:
    if not value:
        return None
    token = value.strip().lower()
    if token in {"480", "480p"}:
        return "480p"
    return "720p"
