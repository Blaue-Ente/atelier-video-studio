from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import httpx
import yaml

from app.cost import estimate_cost as estimate_from_skus
from app.errors import MissingApiKey, ProviderError
from app.http_util import make_client, raise_for_status, read_json
from app.providers.mapping import get_path, interpolate, map_status, omit_empty, request_context
from app.schemas import (
    CancelResult,
    CostEstimate,
    GenerateRequest,
    PollResult,
    SubmitResult,
    VideoModel,
)
from app.secrets import SecretStore


class GenericHttpProvider:
    """Config-driven async video adapter. New providers often need only a YAML file."""

    def __init__(
        self,
        spec: dict[str, Any],
        secrets: SecretStore,
        cache_dir: Path,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        spec_path: Path | None = None,
    ) -> None:
        self.spec = spec
        self.spec_path = spec_path
        self.id = str(spec.get("id") or "generic")
        self.display_name = str(spec.get("display_name") or spec.get("name") or self.id)
        self.docs_url = str(spec.get("docs_url") or "")
        self.unverified = bool(spec.get("unverified", True))
        self.warnings = list(spec.get("warnings") or [])
        self.secrets = secrets
        self.cache_dir = cache_dir
        self._transport = transport
        # "${ENV_NAME}" in base_url keeps a private endpoint address out of the YAML file.
        self.base_url = _expand_env(str(spec.get("base_url") or "")).rstrip("/")
        self._needs_base_url = "$" in str(spec.get("base_url") or "")
        # Give up on a job still waiting for a GPU slot after this many seconds (None = never).
        self.queue_timeout_seconds = spec.get("queue_timeout_seconds")
        self.auth = spec.get("auth") or {}
        self.submit_spec = spec.get("submit") or {}
        self.poll_spec = spec.get("poll") or {}
        self.download_spec = spec.get("download") or {}
        self.cancel_spec = spec.get("cancel") or {}
        self.list_spec = spec.get("list_models") or {}
        self.manual_models = [_model_from_spec(self.id, item) for item in spec.get("models") or []]

    def has_key(self) -> bool:
        if self._needs_base_url and not self.base_url:
            return False
        if self.auth.get("optional"):
            return True
        return bool(self._api_key())

    def supports_cancel(self) -> bool:
        return bool(self.cancel_spec.get("enabled"))

    def public_info(self) -> dict:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "docs_url": self.docs_url,
            "unverified": self.unverified,
            "kind": "generic_http",
            "has_key": self.has_key(),
            "supports_cancel": self.supports_cancel(),
            "warnings": self.warnings,
            "spec_path": str(self.spec_path) if self.spec_path else None,
        }

    def _api_key(self) -> str | None:
        env_key = self.auth.get("env_key")
        if env_key:
            import os

            value = os.environ.get(str(env_key), "").strip()
            if value:
                return value
        return self.secrets.get(self.id)

    def _headers(self, *, require_key: bool = True, send_auth: bool = True) -> dict[str, str]:
        headers = dict(self.auth.get("headers") or {})
        header_name = self.auth.get("header", "Authorization")
        template = self.auth.get("value_template") or self.auth.get("prefix", "Bearer ") + "{{api_key}}"
        key = self._api_key()
        if not key and require_key and not self.auth.get("optional"):
            raise MissingApiKey(self.id)
        if send_auth and key and header_name:
            headers[header_name] = interpolate(template, {"api_key": key})
        if "Content-Type" not in headers:
            headers["Content-Type"] = "application/json"
        return headers

    def _client(self, *, require_key: bool = True, send_auth: bool = True) -> httpx.AsyncClient:
        timeout = float(self.spec.get("timeout_seconds") or 60)
        return make_client(
            timeout=timeout,
            headers=self._headers(require_key=require_key, send_auth=send_auth),
            transport=self._transport,
            base_url=self.base_url,
        )

    async def list_models(self, *, force_refresh: bool = False) -> list[VideoModel]:
        mode = (self.list_spec.get("mode") or "manual").lower()
        models = list(self.manual_models)
        if mode == "http":
            try:
                remote = await self._list_http()
                models = _merge_models(remote, models)
            except Exception:
                if not models:
                    raise
        return models

    async def _list_http(self) -> list[VideoModel]:
        path = self.list_spec.get("path") or "/models"
        method = (self.list_spec.get("method") or "GET").upper()
        async with self._client(require_key=not self.auth.get("optional")) as client:
            response = await client.request(method, path)
            raise_for_status(response)
            data = await read_json(response)
        items_path = self.list_spec.get("items_path") or "data"
        items = get_path(data, items_path, [])
        if not isinstance(items, list):
            items = []
        id_path = self.list_spec.get("id_path") or "id"
        name_path = self.list_spec.get("name_path") or "name"
        out = []
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = str(get_path(item, id_path, "") or "")
            if not model_id:
                continue
            out.append(
                VideoModel(
                    id=model_id,
                    name=str(get_path(item, name_path, model_id) or model_id),
                    provider=self.id,
                    source="live",
                    extra=item,
                )
            )
        return out

    async def get_model(self, model_id: str, *, force_refresh: bool = False) -> VideoModel | None:
        for model in await self.list_models(force_refresh=force_refresh):
            if model.id == model_id:
                return model
        return None

    def estimate_cost(self, model: VideoModel, request: GenerateRequest) -> CostEstimate:
        return estimate_from_skus(model, self._with_defaults(request))

    def _model_extra(self, model_id: str, key: str) -> str | None:
        for model in self.manual_models:
            value = (model.extra or {}).get(key)
            if model.id == model_id and value:
                return str(value)
        return None

    def _model_endpoint(self, model_id: str) -> str | None:
        return self._model_extra(model_id, "endpoint")

    def _with_defaults(self, request: GenerateRequest) -> GenerateRequest:
        """Fill the model's `default_resolution` so the request and the price use the same tier."""
        default = self._model_extra(request.model, "default_resolution")
        if request.resolution or not default:
            return request
        return dataclasses.replace(request, resolution=default)

    def _aspect_size(self, request: GenerateRequest) -> dict[str, Any]:
        """`submit.aspect_sizes` maps an aspect ratio to [width, height] for APIs that want pixels."""
        sizes = self.submit_spec.get("aspect_sizes") or {}
        pick = sizes.get(str(request.aspect_ratio or "")) or sizes.get("default")
        return {"width_px": pick[0], "height_px": pick[1]} if pick else {}

    async def submit(self, request: GenerateRequest) -> SubmitResult:
        request = self._with_defaults(request)
        ctx = request_context(request, {"model_endpoint": self._model_endpoint(request.model) or "",
                                        **_frame_parts(request), **self._aspect_size(request)})
        method = (self.submit_spec.get("method") or "POST").upper()
        path = interpolate(self.submit_spec.get("path") or "/videos", ctx)
        body = omit_empty(interpolate(self.submit_spec.get("json_body") or {}, ctx))
        query = omit_empty(interpolate(self.submit_spec.get("query") or {}, ctx))
        async with self._client() as client:
            response = await client.request(method, path, json=body, params=query or None)
            raise_for_status(response)
            data = await read_json(response)
        mapping = self.submit_spec.get("response") or {}
        remote_id = get_path(data, mapping.get("job_id", "id"))
        if not remote_id:
            raise ProviderError(
                f"{self.display_name} submit response had no job id at '{mapping.get('job_id', 'id')}'.",
                kind="provider",
            )
        status = map_status(get_path(data, mapping.get("status", "status"), "pending"), mapping.get("status_map"))
        polling_url = get_path(data, mapping.get("polling_url", "polling_url"))
        return SubmitResult(
            remote_id=str(remote_id),
            status=str(status or "pending"),
            polling_url=str(polling_url) if polling_url else None,
            raw=data,
        )

    async def poll(self, *, remote_id: str, polling_url: str | None) -> PollResult:
        ctx = {"job_id": remote_id, "polling_url": polling_url}
        mapping = self.poll_spec.get("response") or {}
        if polling_url and self.poll_spec.get("prefer_polling_url", True):
            url = polling_url
            method = (self.poll_spec.get("method") or "GET").upper()
            query = None
        else:
            method = (self.poll_spec.get("method") or "GET").upper()
            url = interpolate(self.poll_spec.get("path") or "/videos/{{job_id}}", ctx)
            query = omit_empty(interpolate(self.poll_spec.get("query") or {}, ctx)) or None
        async with self._client() as client:
            response = await client.request(method, url, params=query)
            raise_for_status(response)
            data = await read_json(response)
        status = map_status(get_path(data, mapping.get("status", "status"), "pending"), mapping.get("status_map"))
        result_url = get_path(data, mapping.get("result_url", "url"))
        urls = []
        if result_url:
            urls = [str(result_url)]
        else:
            raw_urls = get_path(data, mapping.get("unsigned_urls", "unsigned_urls"), [])
            if isinstance(raw_urls, list):
                urls = [str(u) for u in raw_urls]
        error = get_path(data, mapping.get("error", "error"))
        cost = get_path(data, mapping.get("cost", "usage.cost"))
        try:
            cost_usd = float(cost) if cost is not None else None
        except (TypeError, ValueError):
            cost_usd = None
        progress = get_path(data, mapping.get("progress", "progress"))
        try:
            progress_f = float(progress) if progress is not None else None
        except (TypeError, ValueError):
            progress_f = None
        return PollResult(
            status=str(status or "pending"),
            unsigned_urls=urls,
            content_url=urls[0] if urls else None,
            cost_usd=cost_usd,
            error=str(error) if error else None,
            progress=progress_f,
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
        ctx = {"job_id": remote_id, "polling_url": polling_url}
        send_auth = bool(self.download_spec.get("send_auth", True))
        dest.parent.mkdir(parents=True, exist_ok=True)
        candidates = list(urls or [])
        download_path = self.download_spec.get("path")
        if download_path:
            candidates.append(interpolate(download_path, ctx))
        if not candidates:
            raise ProviderError(f"{self.display_name} did not return a video URL to download.", kind="provider")
        last_error: Exception | None = None
        async with self._client(require_key=send_auth, send_auth=send_auth) as client:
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
                except Exception as exc:  # noqa: BLE001
                    last_error = exc
                    continue
        raise last_error or ProviderError("Could not download video content.", kind="provider")

    async def cancel(self, *, remote_id: str, polling_url: str | None) -> CancelResult:
        if not self.supports_cancel():
            return CancelResult(
                ok=False,
                supported=False,
                message=f"{self.display_name} cancel is not configured.",
            )
        ctx = {"job_id": remote_id, "polling_url": polling_url}
        method = (self.cancel_spec.get("method") or "DELETE").upper()
        path = interpolate(self.cancel_spec.get("path") or "/videos/{{job_id}}", ctx)
        query = omit_empty(interpolate(self.cancel_spec.get("query") or {}, ctx)) or None
        body = omit_empty(interpolate(self.cancel_spec.get("json_body") or {}, ctx)) or None
        async with self._client() as client:
            response = await client.request(method, path, params=query, json=body)
            if response.status_code in (404, 405, 501):
                return CancelResult(
                    ok=False,
                    supported=False,
                    message=f"Cancel not supported (HTTP {response.status_code}).",
                )
            raise_for_status(response)
        return CancelResult(ok=True, supported=True, status="cancelled", message="Cancel requested.")


def is_image_spec(spec: dict[str, Any]) -> bool:
    kind = str(spec.get("kind") or "").lower()
    modality = str(spec.get("modality") or "").lower()
    return kind in {"generic_http_image", "image"} or modality == "image"


def _expand_env(value: str) -> str:
    import os

    expanded = os.path.expandvars(value)
    return "" if "$" in expanded else expanded


def _frame_parts(request: Any) -> dict[str, Any]:
    """First frame split for APIs that take raw base64 or a plain URL instead of a data URL."""
    frame = str(getattr(request, "first_frame", None) or "")
    if frame.startswith("data:") and ";base64," in frame:
        return {"first_frame_base64": frame.split(";base64,", 1)[1], "first_frame_http": None}
    if frame.startswith(("http://", "https://")):
        return {"first_frame_base64": None, "first_frame_http": frame}
    return {"first_frame_base64": None, "first_frame_http": None}


def load_generic_specs(
    bundled_dir: Path,
    user_dir: Path,
    *,
    images: bool = False,
) -> list[tuple[dict[str, Any], Path]]:
    specs: list[tuple[dict[str, Any], Path]] = []
    for folder in (bundled_dir, user_dir):
        if not folder.is_dir():
            continue
        for path in sorted(list(folder.glob("*.yaml")) + list(folder.glob("*.yml"))):
            if ".example." in path.name:
                continue
            spec = _load_yaml(path)
            if not spec:
                continue
            if is_image_spec(spec) != images:
                continue
            specs.append((spec, path))
    return specs


def _load_yaml(path: Path) -> dict[str, Any] | None:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    return raw if isinstance(raw, dict) else None


def _model_from_spec(provider_id: str, item: dict[str, Any]) -> VideoModel:
    return VideoModel(
        id=str(item.get("id") or ""),
        name=str(item.get("name") or item.get("id") or "Unnamed"),
        provider=provider_id,
        description=str(item.get("description") or ""),
        supported_durations=list(item.get("supported_durations") or []),
        supported_resolutions=list(item.get("supported_resolutions") or []),
        supported_aspect_ratios=list(item.get("supported_aspect_ratios") or []),
        supported_sizes=list(item.get("supported_sizes") or []),
        supported_frame_images=list(item.get("supported_frame_images") or []),
        pricing_skus=item.get("pricing_skus") if isinstance(item.get("pricing_skus"), dict) else {},
        allowed_passthrough_parameters=list(item.get("allowed_passthrough_parameters") or []),
        generate_audio=item.get("generate_audio") if isinstance(item.get("generate_audio"), bool) else None,
        seed=item.get("seed") if isinstance(item.get("seed"), bool) else None,
        source="config",
        extra={k: v for k, v in item.items() if k not in {
            "id", "name", "description", "supported_durations", "supported_resolutions",
            "supported_aspect_ratios", "supported_sizes", "supported_frame_images",
            "pricing_skus", "allowed_passthrough_parameters", "generate_audio", "seed",
        }},
    )


def _merge_models(primary: list[VideoModel], extra: list[VideoModel]) -> list[VideoModel]:
    seen = {m.id for m in primary}
    out = list(primary)
    for model in extra:
        if model.id not in seen:
            out.append(model)
            seen.add(model.id)
    return out
