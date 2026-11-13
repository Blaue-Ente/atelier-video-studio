from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.cost import estimate_cost as estimate_from_skus
from app.errors import MissingApiKey, ProviderError
from app.http_util import make_client, raise_for_status, read_json
from app.images import openrouter_frame, openrouter_reference
from app.schemas import (
    CancelResult,
    CostEstimate,
    GenerateRequest,
    PollResult,
    SubmitResult,
    VideoModel,
)
from app.secrets import SecretStore

DEFAULT_BASE = "https://openrouter.ai/api/v1"
MODELS_CACHE_TTL_SECONDS = 60 * 60


class OpenRouterProvider:
    id = "openrouter"
    display_name = "OpenRouter"
    docs_url = "https://openrouter.ai/docs/guides/overview/multimodal/video-generation"
    unverified = False

    def __init__(
        self,
        secrets: SecretStore,
        cache_dir: Path,
        *,
        base_url: str = DEFAULT_BASE,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.secrets = secrets
        self.cache_path = cache_dir / "openrouter-models.json"
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self._memory: tuple[float, list[VideoModel]] | None = None

    def has_key(self) -> bool:
        return bool(self.secrets.get(self.id))

    def supports_cancel(self) -> bool:
        # OpenRouter documents cancelled/expired statuses and webhooks, but the
        # public SDK has no cancel method. We try DELETE and treat 404 as unsupported.
        return True

    def public_info(self) -> dict:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "docs_url": self.docs_url,
            "unverified": self.unverified,
            "kind": "openrouter",
            "has_key": self.has_key(),
            "supports_cancel": True,
            "cancel_note": "Tries DELETE /api/v1/videos/{id}. OpenRouter may return 404 if cancel is not enabled.",
        }

    def _headers(self) -> dict[str, str]:
        key = self.secrets.get(self.id)
        if not key:
            raise MissingApiKey(self.id)
        return {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://127.0.0.1",
            "X-Title": "Atelier Local Video",
        }

    def _optional_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "HTTP-Referer": "http://127.0.0.1",
            "X-Title": "Atelier Local Video",
        }
        key = self.secrets.get(self.id)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _client(self, *, auth_required: bool = True) -> httpx.AsyncClient:
        headers = self._headers() if auth_required else self._optional_headers()
        return make_client(timeout=60.0, headers=headers, transport=self._transport, base_url=self.base_url)

    async def list_models(self, *, force_refresh: bool = False) -> list[VideoModel]:
        import time

        if not force_refresh and self._memory:
            ts, models = self._memory
            if time.time() - ts < MODELS_CACHE_TTL_SECONDS:
                return models
        if not force_refresh:
            cached = _read_cache(self.cache_path)
            if cached:
                models = [_model_from_api(item) for item in cached]
                self._memory = (time.time(), models)
                return models

        async with self._client(auth_required=False) as client:
            response = await client.get("/videos/models")
            raise_for_status(response)
            payload = await read_json(response)
        items = payload.get("data") if isinstance(payload.get("data"), list) else []
        _write_cache(self.cache_path, items)
        models = [_model_from_api(item) for item in items]
        self._memory = (time.time(), models)
        return models

    async def get_model(self, model_id: str, *, force_refresh: bool = False) -> VideoModel | None:
        models = await self.list_models(force_refresh=force_refresh)
        for model in models:
            if model.id == model_id or model.extra.get("canonical_slug") == model_id:
                return model
        return None

    def estimate_cost(self, model: VideoModel, request: GenerateRequest) -> CostEstimate:
        return estimate_from_skus(model, request)

    async def submit(self, request: GenerateRequest) -> SubmitResult:
        body = _build_submit_body(request)
        async with self._client() as client:
            response = await client.post("/videos", json=body)
            raise_for_status(response)
            data = await read_json(response)
        remote_id = str(data.get("id") or "")
        if not remote_id:
            raise ProviderError("OpenRouter submit response had no job id.", kind="provider")
        polling_url = data.get("polling_url")
        if isinstance(polling_url, str) and polling_url.startswith("/"):
            parsed = urlparse(self.base_url)
            polling_url = f"{parsed.scheme}://{parsed.netloc}{polling_url}"
        return SubmitResult(
            remote_id=remote_id,
            status=str(data.get("status") or "pending"),
            polling_url=polling_url,
            raw=data,
        )

    async def poll(self, *, remote_id: str, polling_url: str | None) -> PollResult:
        url = polling_url or f"{self.base_url}/videos/{remote_id}"
        async with self._client() as client:
            response = await client.get(url)
            raise_for_status(response)
            data = await read_json(response)
        status = str(data.get("status") or "pending")
        urls = data.get("unsigned_urls") or []
        if not isinstance(urls, list):
            urls = []
        cost = None
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        if usage.get("cost") is not None:
            try:
                cost = float(usage["cost"])
            except (TypeError, ValueError):
                cost = None
        error = data.get("error")
        if isinstance(error, dict):
            error = error.get("message") or json.dumps(error)
        return PollResult(
            status=status,
            unsigned_urls=[str(u) for u in urls],
            content_url=str(urls[0]) if urls else f"{self.base_url}/videos/{remote_id}/content?index=0",
            cost_usd=cost,
            error=str(error) if error else None,
            raw=data,
            generation_id=str(data["generation_id"]) if data.get("generation_id") else None,
        )

    async def download(
        self,
        *,
        remote_id: str,
        polling_url: str | None,
        dest: Path,
        urls: list[str] | None = None,
    ) -> Path:
        candidates = list(urls or [])
        candidates.append(f"{self.base_url}/videos/{remote_id}/content?index=0")
        dest.parent.mkdir(parents=True, exist_ok=True)
        last_error: Exception | None = None
        async with self._client() as client:
            for url in candidates:
                try:
                    async with client.stream("GET", url) as response:
                        raise_for_status(response)
                        with dest.open("wb") as handle:
                            async for chunk in response.aiter_bytes():
                                handle.write(chunk)
                    if dest.stat().st_size == 0:
                        raise ProviderError("Downloaded video was empty.", kind="provider")
                    return dest
                except Exception as exc:  # noqa: BLE001 — try the next URL
                    last_error = exc
                    continue
        raise last_error or ProviderError("Could not download video content.", kind="provider")

    async def cancel(self, *, remote_id: str, polling_url: str | None) -> CancelResult:
        url = polling_url or f"{self.base_url}/videos/{remote_id}"
        async with self._client() as client:
            response = await client.delete(url)
            if response.status_code == 404:
                return CancelResult(
                    ok=False,
                    supported=False,
                    message="OpenRouter has no documented cancel endpoint (DELETE returned 404).",
                )
            if response.status_code in (405, 501):
                return CancelResult(
                    ok=False,
                    supported=False,
                    message=f"Cancel is not supported (HTTP {response.status_code}).",
                )
            raise_for_status(response)
            try:
                data = await read_json(response)
                status = str(data.get("status") or "cancelled")
            except ProviderError:
                status = "cancelled"
        return CancelResult(ok=True, supported=True, status=status, message="Cancel requested.")


def _build_submit_body(request: GenerateRequest) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": request.model,
        "prompt": request.prompt,
    }
    if request.duration is not None:
        body["duration"] = request.duration
    if request.resolution:
        body["resolution"] = request.resolution
    if request.aspect_ratio:
        body["aspect_ratio"] = request.aspect_ratio
    if request.size:
        body["size"] = request.size
    if request.generate_audio is not None:
        body["generate_audio"] = request.generate_audio
    if request.seed is not None:
        body["seed"] = request.seed
    frames = []
    if request.first_frame:
        frames.append(openrouter_frame(request.first_frame, "first_frame"))
    if request.last_frame:
        frames.append(openrouter_frame(request.last_frame, "last_frame"))
    if frames:
        body["frame_images"] = frames
    if request.style_references:
        body["input_references"] = [openrouter_reference(url) for url in request.style_references]
    if request.provider_options:
        body["provider"] = request.provider_options
    return body


def _model_from_api(item: dict[str, Any]) -> VideoModel:
    return VideoModel(
        id=str(item.get("id") or ""),
        name=str(item.get("name") or item.get("id") or "Unnamed"),
        provider="openrouter",
        description=str(item.get("description") or ""),
        supported_durations=_as_list(item.get("supported_durations")),
        supported_resolutions=_as_list(item.get("supported_resolutions")),
        supported_aspect_ratios=_as_list(item.get("supported_aspect_ratios")),
        supported_sizes=_as_list(item.get("supported_sizes")),
        supported_frame_images=_as_list(item.get("supported_frame_images")),
        pricing_skus=item.get("pricing_skus") if isinstance(item.get("pricing_skus"), dict) else {},
        allowed_passthrough_parameters=_as_list(item.get("allowed_passthrough_parameters")),
        generate_audio=item.get("generate_audio") if isinstance(item.get("generate_audio"), bool) else None,
        seed=item.get("seed") if isinstance(item.get("seed"), bool) else None,
        source="live",
        extra={k: v for k, v in item.items() if k not in {
            "id", "name", "description", "supported_durations", "supported_resolutions",
            "supported_aspect_ratios", "supported_sizes", "supported_frame_images",
            "pricing_skus", "allowed_passthrough_parameters", "generate_audio", "seed",
        }},
    )


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _read_cache(path: Path) -> list[dict[str, Any]] | None:
    import time

    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    ts = payload.get("saved_at")
    items = payload.get("data")
    if not isinstance(items, list):
        return None
    if isinstance(ts, (int, float)) and time.time() - ts > MODELS_CACHE_TTL_SECONDS:
        return None
    return items


def _write_cache(path: Path, items: list[dict[str, Any]]) -> None:
    import time

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"saved_at": time.time(), "data": items}, indent=2),
        encoding="utf-8",
    )
