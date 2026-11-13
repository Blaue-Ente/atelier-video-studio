from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any

import httpx

from app.cost import estimate_image_cost
from app.errors import MissingApiKey, ProviderError
from app.http_util import make_client, raise_for_status, read_json
from app.images import openrouter_reference, sniff_image_mime
from app.providers.openrouter import DEFAULT_BASE, MODELS_CACHE_TTL_SECONDS
from app.schemas import CostEstimate, ImageBytes, ImageGenerateRequest, ImageGenerateResult, ImageModel
from app.secrets import SecretStore


class OpenRouterImageProvider:
    """OpenRouter still-image generation.

    Lists models from GET /models?output_modalities=image (plus /images/models
    when that catalogue exists). Generates with POST /images when the dedicated
    Image API accepts the request; falls back to chat completions with
    modalities: ["image", "text"] as documented for image-capable chat models.
    """

    id = "openrouter"
    display_name = "OpenRouter"
    docs_url = "https://openrouter.ai/docs/guides/overview/multimodal/image-generation"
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
        self.cache_path = cache_dir / "openrouter-image-models.json"
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self._memory: tuple[float, list[ImageModel]] | None = None

    def has_key(self) -> bool:
        return bool(self.secrets.get(self.id))

    def public_info(self) -> dict:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "docs_url": self.docs_url,
            "unverified": self.unverified,
            "kind": "openrouter_image",
            "modality": "image",
            "has_key": self.has_key(),
        }

    def _headers(self) -> dict[str, str]:
        key = self.secrets.get(self.id)
        if not key:
            raise MissingApiKey(self.id)
        return {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://127.0.0.1",
            "X-Title": "Atelier Local Studio",
        }

    def _optional_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "HTTP-Referer": "http://127.0.0.1",
            "X-Title": "Atelier Local Studio",
        }
        key = self.secrets.get(self.id)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _client(self, *, auth_required: bool = True) -> httpx.AsyncClient:
        headers = self._headers() if auth_required else self._optional_headers()
        return make_client(timeout=120.0, headers=headers, transport=self._transport, base_url=self.base_url)

    async def list_models(self, *, force_refresh: bool = False) -> list[ImageModel]:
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

        items = await self._fetch_catalogue()
        _write_cache(self.cache_path, items)
        models = [_model_from_api(item) for item in items]
        self._memory = (time.time(), models)
        return models

    async def _fetch_catalogue(self) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        seen: set[str] = set()
        async with self._client(auth_required=False) as client:
            for path, params in (
                ("/models", {"output_modalities": "image"}),
                ("/images/models", None),
                ("/models", None),
            ):
                try:
                    response = await client.get(path, params=params)
                    if response.status_code == 404:
                        continue
                    raise_for_status(response)
                    payload = await read_json(response)
                except ProviderError:
                    continue
                rows = payload.get("data") if isinstance(payload.get("data"), list) else []
                for item in rows:
                    if not isinstance(item, dict):
                        continue
                    if path != "/images/models" and not _outputs_image(item):
                        continue
                    model_id = str(item.get("id") or "")
                    if not model_id or model_id in seen:
                        continue
                    seen.add(model_id)
                    collected.append(item)
                if collected and path == "/models" and params is not None:
                    # Prefer the filtered models endpoint when it returns rows.
                    break
        return collected

    async def get_model(self, model_id: str, *, force_refresh: bool = False) -> ImageModel | None:
        for model in await self.list_models(force_refresh=force_refresh):
            if model.id == model_id:
                return model
        return None

    def estimate_cost(self, model: ImageModel, request: ImageGenerateRequest) -> CostEstimate:
        return estimate_image_cost(model, request)

    async def generate(self, request: ImageGenerateRequest) -> ImageGenerateResult:
        try:
            return await self._generate_images_api(request)
        except ProviderError as exc:
            if exc.status_code not in {404, 405, 501}:
                raise
        return await self._generate_chat(request)

    async def _generate_images_api(self, request: ImageGenerateRequest) -> ImageGenerateResult:
        body: dict[str, Any] = {
            "model": request.model,
            "prompt": request.prompt,
            "n": max(1, int(request.n or 1)),
        }
        if request.aspect_ratio:
            body["aspect_ratio"] = request.aspect_ratio
        if request.size:
            body["size"] = request.size
        if request.resolution:
            body["resolution"] = request.resolution
        if request.seed is not None:
            body["seed"] = request.seed
        if request.negative_prompt:
            body["negative_prompt"] = request.negative_prompt
        if request.input_images:
            body["input_references"] = [openrouter_reference(url) for url in request.input_images]
        if request.provider_options:
            body["provider"] = request.provider_options
        async with self._client() as client:
            response = await client.post("/images", json=body)
            raise_for_status(response)
            data = await read_json(response)
        images = extract_images(data)
        if not images:
            raise ProviderError("OpenRouter /images returned no image payloads.", kind="provider")
        return ImageGenerateResult(images=images, cost_usd=_cost_from(data), raw=data)

    async def _generate_chat(self, request: ImageGenerateRequest) -> ImageGenerateResult:
        content: Any
        if request.input_images:
            parts: list[dict[str, Any]] = [{"type": "text", "text": request.prompt}]
            for url in request.input_images:
                parts.append({"type": "image_url", "image_url": {"url": url}})
            content = parts
        else:
            content = request.prompt
        body: dict[str, Any] = {
            "model": request.model,
            "modalities": ["image", "text"],
            "messages": [{"role": "user", "content": content}],
        }
        if request.n and request.n > 1:
            body["n"] = request.n
        if request.seed is not None:
            body["seed"] = request.seed
        if request.aspect_ratio or request.size:
            body["image_config"] = {}
            if request.aspect_ratio:
                body["image_config"]["aspect_ratio"] = request.aspect_ratio
            if request.size:
                body["image_config"]["size"] = request.size
        if request.provider_options:
            body["provider"] = request.provider_options
        async with self._client() as client:
            response = await client.post("/chat/completions", json=body)
            raise_for_status(response)
            data = await read_json(response)
        images = extract_images(data)
        if not images:
            raise ProviderError(
                "Chat completion returned no images. The model may not emit image modalities.",
                kind="provider",
            )
        return ImageGenerateResult(images=images, cost_usd=_cost_from(data), raw=data)


def extract_images(data: dict[str, Any]) -> list[ImageBytes]:
    found: list[ImageBytes] = []
    rows = []
    if isinstance(data.get("data"), list):
        rows.extend(data["data"])
    if isinstance(data.get("images"), list):
        rows.extend(data["images"])
    choices = data.get("choices")
    if isinstance(choices, list):
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
            if isinstance(message.get("images"), list):
                rows.extend(message["images"])
            content = message.get("content")
            if isinstance(content, list):
                rows.extend(content)
            elif isinstance(content, str) and "data:image" in content:
                found.extend(_images_from_markdown(content))
    for item in rows:
        parsed = _one_image(item)
        if parsed:
            found.append(parsed)
    return found


def _one_image(item: Any) -> ImageBytes | None:
    if isinstance(item, str):
        return _from_url_or_b64(item)
    if not isinstance(item, dict):
        return None
    b64 = item.get("b64_json") or item.get("image_base64") or item.get("base64")
    if isinstance(b64, str) and b64.strip():
        raw = b64.strip()
        if raw.startswith("data:"):
            return _from_url_or_b64(raw)
        try:
            data = base64.b64decode(raw)
        except Exception:
            return None
        return ImageBytes(data=data, mime=sniff_image_mime(data))
    url = item.get("url")
    image_url = item.get("image_url")
    if isinstance(image_url, dict):
        url = image_url.get("url") or url
    elif isinstance(image_url, str):
        url = image_url
    if isinstance(url, str) and url.strip():
        return _from_url_or_b64(url.strip())
    return None


def _from_url_or_b64(value: str) -> ImageBytes | None:
    if value.startswith("data:"):
        header, _, payload = value.partition(",")
        mime = "image/png"
        if ":" in header:
            mime = header.split(":", 1)[1].split(";", 1)[0] or mime
        try:
            data = base64.b64decode(payload)
        except Exception:
            return None
        return ImageBytes(data=data, mime=mime, url=value)
    if value.startswith("http://") or value.startswith("https://"):
        return ImageBytes(data=b"", mime="image/png", url=value)
    return None


def _images_from_markdown(text: str) -> list[ImageBytes]:
    out = []
    marker = "data:image"
    start = 0
    while True:
        idx = text.find(marker, start)
        if idx < 0:
            break
        end = text.find(")", idx)
        chunk = text[idx : end if end > idx else idx + 200]
        parsed = _from_url_or_b64(chunk.split()[0].rstrip(")"))
        if parsed:
            out.append(parsed)
        start = idx + 5
    return out


def _cost_from(data: dict[str, Any]) -> float | None:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    if usage.get("cost") is not None:
        try:
            return float(usage["cost"])
        except (TypeError, ValueError):
            return None
    return None


def _outputs_image(item: dict[str, Any]) -> bool:
    arch = item.get("architecture") if isinstance(item.get("architecture"), dict) else {}
    outputs = arch.get("output_modalities") or arch.get("output_modality") or []
    if isinstance(outputs, str):
        outputs = [outputs]
    if any(str(x).lower() == "image" for x in outputs):
        return True
    modality = str(arch.get("modality") or "").lower()
    return "image" in modality and "text->image" in modality.replace(" ", "")


def _model_from_api(item: dict[str, Any]) -> ImageModel:
    arch = item.get("architecture") if isinstance(item.get("architecture"), dict) else {}
    params = item.get("supported_parameters") or {}
    aspect = _enum_values(params, "aspect_ratio") or _as_list(item.get("supported_aspect_ratios"))
    sizes = _enum_values(params, "size") or _as_list(item.get("supported_sizes"))
    resolutions = _enum_values(params, "resolution") or _as_list(item.get("supported_resolutions"))
    max_n = _max_n(params) or int(item.get("max_n") or 4)
    input_mods = arch.get("input_modalities") or []
    if isinstance(input_mods, str):
        input_mods = [input_mods]
    pricing = arch.get("pricing") if isinstance(arch.get("pricing"), dict) else item.get("pricing")
    extra = dict(item)
    if pricing and "pricing" not in extra:
        extra["pricing"] = pricing
    return ImageModel(
        id=str(item.get("id") or ""),
        name=str(item.get("name") or item.get("id") or "Unnamed"),
        provider="openrouter",
        description=str(item.get("description") or ""),
        supported_aspect_ratios=aspect,
        supported_sizes=sizes,
        supported_resolutions=resolutions,
        max_n=max_n,
        negative_prompt=_param_present(params, "negative_prompt"),
        seed=_param_present(params, "seed") if params else (item.get("seed") if isinstance(item.get("seed"), bool) else None),
        input_images=True if any(str(x).lower() == "image" for x in input_mods) else None,
        pricing_skus=item.get("pricing_skus") if isinstance(item.get("pricing_skus"), dict) else {},
        source="live",
        extra=extra,
    )


def _enum_values(params: Any, name: str) -> list[str]:
    if not isinstance(params, dict):
        return []
    spec = params.get(name)
    if isinstance(spec, dict):
        values = spec.get("values") or spec.get("enum") or spec.get("supported") or []
        return [str(v) for v in values] if isinstance(values, list) else []
    return []


def _max_n(params: Any) -> int | None:
    if not isinstance(params, dict):
        return None
    spec = params.get("n")
    if isinstance(spec, dict):
        for key in ("max", "maximum", "to"):
            if spec.get(key) is not None:
                try:
                    return int(spec[key])
                except (TypeError, ValueError):
                    return None
    return None


def _param_present(params: Any, name: str) -> bool | None:
    if isinstance(params, list):
        return name in params or None
    if isinstance(params, dict):
        if name not in params:
            return None
        value = params[name]
        if isinstance(value, bool):
            return value
        return True
    return None


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _read_cache(path: Path) -> list[dict[str, Any]] | None:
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
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"saved_at": time.time(), "data": items}, indent=2), encoding="utf-8")
