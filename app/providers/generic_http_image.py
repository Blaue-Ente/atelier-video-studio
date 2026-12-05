from __future__ import annotations

import asyncio
import base64
from typing import Any

import httpx

from app.compose import parse_size, size_from_aspect
from app.cost import estimate_image_cost
from app.errors import ProviderError
from app.http_util import raise_for_status, read_json
from app.images import sniff_image_mime
from app.providers.generic_http import GenericHttpProvider, load_generic_specs
from app.providers.mapping import get_path, interpolate, omit_empty, request_context
from app.providers.openrouter_images import extract_images
from app.schemas import (
    CostEstimate,
    ImageBytes,
    ImageGenerateRequest,
    ImageGenerateResult,
    ImageModel,
    VideoModel,
)
from app.secrets import SecretStore


class GenericHttpImageProvider(GenericHttpProvider):
    """YAML-driven still-image adapter (Novita txt2img, Flux, …)."""

    def public_info(self) -> dict:
        info = super().public_info()
        info["kind"] = "generic_http_image"
        info["modality"] = "image"
        return info

    async def list_models(self, *, force_refresh: bool = False) -> list[ImageModel]:  # type: ignore[override]
        videos = await super().list_models(force_refresh=force_refresh)
        return [_to_image_model(m) for m in videos]

    async def get_model(self, model_id: str, *, force_refresh: bool = False) -> ImageModel | None:  # type: ignore[override]
        for model in await self.list_models(force_refresh=force_refresh):
            if model.id == model_id:
                return model
        return None

    def estimate_cost(self, model: ImageModel, request: ImageGenerateRequest) -> CostEstimate:  # type: ignore[override]
        return estimate_image_cost(model, request)

    async def generate(self, request: ImageGenerateRequest) -> ImageGenerateResult:
        width, height = request.width, request.height
        if width is None or height is None:
            parsed = parse_size(request.size)
            width = width or parsed[0]
            height = height or parsed[1]
        if width is None or height is None:
            parsed = size_from_aspect(request.aspect_ratio)
            width = width or parsed[0]
            height = height or parsed[1]
        ctx = request_context(
            request,
            {
                "model_endpoint": self._model_endpoint(request.model) or "",
                "width": width,
                "height": height,
                "n": request.n,
                "negative_prompt": request.negative_prompt,
                "first_image": (request.input_images[0] if request.input_images else None),
            },
        )
        method = (self.submit_spec.get("method") or "POST").upper()
        path = interpolate(self.submit_spec.get("path") or "/images", ctx)
        body = omit_empty(interpolate(self.submit_spec.get("json_body") or {}, ctx))
        query = omit_empty(interpolate(self.submit_spec.get("query") or {}, ctx))
        async with self._client() as client:
            response = await client.request(method, path, json=body, params=query or None)
            raise_for_status(response)
            data = await read_json(response)
        mapping = self.submit_spec.get("response") or {}
        images = _extract_configured(data, mapping) or extract_images(data)
        cost = _cost(data, mapping)
        if images:
            images = await self._materialize(images)
            return ImageGenerateResult(images=images, cost_usd=cost, raw=data)
        remote_id = get_path(data, mapping.get("job_id", "task_id")) or get_path(data, mapping.get("job_id", "id"))
        if not remote_id:
            raise ProviderError(
                f"{self.display_name} image response had neither images nor a job id.",
                kind="provider",
            )
        polling_url = get_path(data, mapping.get("polling_url", "polling_url"))
        poll = await self._wait_for_job(str(remote_id), str(polling_url) if polling_url else None)
        images = extract_images(poll.raw) if poll.raw else []
        if not images and poll.unsigned_urls:
            images = [ImageBytes(data=b"", mime="image/png", url=url) for url in poll.unsigned_urls]
        if not images:
            raise ProviderError(f"{self.display_name} completed without image URLs.", kind="provider")
        images = await self._materialize(images)
        return ImageGenerateResult(images=images, cost_usd=poll.cost_usd or cost, raw=poll.raw)

    async def _wait_for_job(self, remote_id: str, polling_url: str | None):
        for _ in range(120):
            result = await self.poll(remote_id=remote_id, polling_url=polling_url)
            if result.status in {"completed", "failed", "cancelled", "expired"}:
                if result.status != "completed":
                    raise ProviderError(
                        result.error or f"{self.display_name} image job {result.status}.",
                        kind="provider",
                    )
                return result
            await asyncio.sleep(0.25)
        raise ProviderError(f"{self.display_name} image job timed out while polling.", kind="provider")

    async def _materialize(self, images: list[ImageBytes]) -> list[ImageBytes]:
        out: list[ImageBytes] = []
        for image in images:
            if image.data:
                out.append(image)
                continue
            if not image.url:
                continue
            if image.url.startswith("data:"):
                continue
            send_auth = bool(self.download_spec.get("send_auth", True))
            async with self._client(require_key=send_auth, send_auth=send_auth) as client:
                response = await client.get(image.url)
                raise_for_status(response)
                data = response.content
            if not data:
                continue
            out.append(ImageBytes(data=data, mime=sniff_image_mime(data), url=image.url, seed=image.seed))
        if not out:
            raise ProviderError(f"{self.display_name} returned image URLs that could not be downloaded.", kind="provider")
        return out


def load_image_specs(bundled_dir: Path, user_dir: Path) -> list[tuple[dict[str, Any], Path]]:
    return load_generic_specs(bundled_dir, user_dir, images=True)


def build_image_providers(
    bundled_dir: Path,
    user_dir: Path,
    secrets: SecretStore,
    cache_dir: Path,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[GenericHttpImageProvider]:
    providers = []
    for spec, spec_path in load_image_specs(bundled_dir, user_dir):
        providers.append(
            GenericHttpImageProvider(
                spec,
                secrets,
                cache_dir,
                transport=transport,
                spec_path=spec_path,
            )
        )
    return providers


def _to_image_model(model: VideoModel) -> ImageModel:
    extra = dict(model.extra or {})
    max_n = extra.get("max_n") or extra.get("n") or 4
    try:
        max_n_i = int(max_n)
    except (TypeError, ValueError):
        max_n_i = 4
    max_refs = extra.get("max_input_images")
    if isinstance(max_refs, bool) or not isinstance(max_refs, (int, str)):
        max_refs = None
    try:
        max_refs_i = int(max_refs) if max_refs is not None else None
    except ValueError:
        max_refs_i = None  # unreadable: the default limit applies (app/cast_refs.py)
    return ImageModel(
        id=model.id,
        name=model.name,
        provider=model.provider,
        description=model.description,
        supported_aspect_ratios=model.supported_aspect_ratios,
        supported_sizes=model.supported_sizes,
        supported_resolutions=model.supported_resolutions,
        max_n=max_n_i,
        negative_prompt=extra.get("negative_prompt") if isinstance(extra.get("negative_prompt"), bool) else None,
        seed=model.seed,
        input_images=extra.get("input_images") if isinstance(extra.get("input_images"), bool) else None,
        max_input_images=max_refs_i,
        pricing_skus=model.pricing_skus,
        source=model.source,
        extra=extra,
    )


def _extract_configured(data: dict[str, Any], mapping: dict[str, Any]) -> list[ImageBytes]:
    found: list[ImageBytes] = []
    images = get_path(data, mapping.get("images"), None)
    if isinstance(images, list):
        for item in images:
            parsed = _configured_one(item, mapping)
            if parsed:
                found.append(parsed)
    if found:
        return found
    b64 = get_path(data, mapping.get("image_b64"))
    url = get_path(data, mapping.get("image_url"))
    if isinstance(b64, str) and b64.strip():
        try:
            raw = base64.b64decode(b64)
            found.append(ImageBytes(data=raw, mime=sniff_image_mime(raw)))
        except Exception:
            pass
    if isinstance(url, str) and url.strip():
        found.append(ImageBytes(data=b"", mime="image/png", url=url.strip()))
    return found


def _configured_one(item: Any, mapping: dict[str, Any]) -> ImageBytes | None:
    if isinstance(item, str):
        if item.startswith("http"):
            return ImageBytes(data=b"", mime="image/png", url=item)
        try:
            raw = base64.b64decode(item)
            return ImageBytes(data=raw, mime=sniff_image_mime(raw))
        except Exception:
            return None
    if not isinstance(item, dict):
        return None
    b64_path = mapping.get("item_b64", "image_base64")
    url_path = mapping.get("item_url", "image_url")
    b64 = get_path(item, b64_path) or item.get("b64_json") or item.get("image_base64")
    url = get_path(item, url_path) or item.get("url") or item.get("image_url")
    if isinstance(url, dict):
        url = url.get("url")
    if isinstance(b64, str) and b64.strip() and not b64.startswith("http"):
        try:
            raw = base64.b64decode(b64)
            return ImageBytes(data=raw, mime=sniff_image_mime(raw), url=str(url) if url else None)
        except Exception:
            pass
    if isinstance(url, str) and url.strip():
        return ImageBytes(data=b"", mime="image/png", url=url.strip())
    return None


def _cost(data: dict[str, Any], mapping: dict[str, Any]) -> float | None:
    raw = get_path(data, mapping.get("cost", "usage.cost"))
    try:
        return float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None
