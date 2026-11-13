from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.errors import AtelierError
from app.paths import Paths
from app.providers.fal import FalProvider
from app.providers.generic_http import GenericHttpProvider, load_generic_specs
from app.providers.openrouter import OpenRouterProvider
from app.schemas import VideoModel
from app.secrets import SecretStore


class ProviderRegistry:
    def __init__(
        self,
        paths: Paths,
        secrets: SecretStore,
        *,
        extra_providers: list[Any] | None = None,
        skip_disk_providers: bool = False,
        include_openrouter: bool = True,
        include_fal: bool = True,
    ) -> None:
        self.paths = paths
        self.secrets = secrets
        self._providers: dict[str, Any] = {}
        if include_openrouter:
            openrouter = OpenRouterProvider(secrets, paths.cache_dir)
            self.register(openrouter)
        if include_fal:
            self.register(FalProvider(secrets, paths.cache_dir))
        if not skip_disk_providers:
            for spec, spec_path in load_generic_specs(paths.bundled_providers_dir, paths.providers_dir):
                provider = GenericHttpProvider(spec, secrets, paths.cache_dir, spec_path=spec_path)
                self.register(provider)
        for provider in extra_providers or []:
            self.register(provider)

    def register(self, provider: Any) -> None:
        self._providers[provider.id] = provider

    def get(self, provider_id: str) -> Any:
        try:
            return self._providers[provider_id]
        except KeyError as exc:
            raise AtelierError(
                f"Unknown provider '{provider_id}'. Available: {', '.join(self.ids()) or '(none)'}",
                code="unknown_provider",
                status_code=404,
            ) from exc

    def ids(self) -> list[str]:
        return list(self._providers.keys())

    def list_public(self) -> list[dict]:
        return [provider.public_info() for provider in self._providers.values()]

    async def list_models(self, provider_id: str | None = None, *, force_refresh: bool = False) -> list[VideoModel]:
        targets = [self.get(provider_id)] if provider_id else list(self._providers.values())
        models: list[VideoModel] = []
        errors: dict[str, str] = {}
        for provider in targets:
            try:
                found = await provider.list_models(force_refresh=force_refresh)
            except Exception as exc:  # noqa: BLE001 — keep other providers usable
                errors[provider.id] = str(exc)
                found = []
            models.extend(found)
        manuals = load_manual_models(self.paths)
        if provider_id:
            manuals = [m for m in manuals if m.provider == provider_id]
        models = _merge_manual(models, manuals)
        if errors:
            for model in models:
                model.extra.setdefault("provider_errors", errors)
        return models

    async def resolve_model(self, provider_id: str, model_id: str) -> VideoModel:
        provider = self.get(provider_id)
        model = await provider.get_model(model_id)
        if model:
            manuals = [m for m in load_manual_models(self.paths) if m.provider == provider_id and m.id == model_id]
            if manuals:
                return _overlay_manual(model, manuals[0])
            return model
        for manual in load_manual_models(self.paths):
            if manual.provider == provider_id and manual.id == model_id:
                return manual
        raise AtelierError(
            f"Model '{model_id}' is not in the {provider_id} catalogue. Refresh models or add a manual entry.",
            code="unknown_model",
            status_code=404,
        )


def load_manual_models(paths: Paths) -> list[VideoModel]:
    path = paths.data_dir / "manual_models.json"
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    models: list[VideoModel] = []
    if isinstance(raw, dict):
        for provider_id, items in raw.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    item = dict(item)
                    item["provider"] = provider_id
                    item["source"] = "manual"
                    models.append(VideoModel.from_dict(item))
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                item = dict(item)
                item["source"] = "manual"
                models.append(VideoModel.from_dict(item))
    return models


def save_manual_model(paths: Paths, model: VideoModel) -> None:
    path = paths.data_dir / "manual_models.json"
    data: dict[str, list] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = {
                    str(k): list(v) for k, v in loaded.items() if isinstance(v, list)
                }
        except (OSError, json.JSONDecodeError):
            data = {}
    bucket = data.setdefault(model.provider, [])
    bucket[:] = [item for item in bucket if item.get("id") != model.id]
    payload = model.to_dict()
    payload["source"] = "manual"
    bucket.append(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def delete_manual_model(paths: Paths, provider_id: str, model_id: str) -> bool:
    path = paths.data_dir / "manual_models.json"
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict) or provider_id not in data:
        return False
    before = list(data[provider_id])
    data[provider_id] = [item for item in before if item.get("id") != model_id]
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return len(data[provider_id]) != len(before)


def _merge_manual(live: list[VideoModel], manuals: list[VideoModel]) -> list[VideoModel]:
    index = {(m.provider, m.id): i for i, m in enumerate(live)}
    out = list(live)
    for manual in manuals:
        key = (manual.provider, manual.id)
        if key in index:
            out[index[key]] = _overlay_manual(out[index[key]], manual)
        else:
            out.append(manual)
    return out


def _overlay_manual(live: VideoModel, manual: VideoModel) -> VideoModel:
    merged = VideoModel.from_dict(live.to_dict())
    for field_name in (
        "name",
        "description",
        "supported_durations",
        "supported_resolutions",
        "supported_aspect_ratios",
        "supported_sizes",
        "supported_frame_images",
        "pricing_skus",
        "allowed_passthrough_parameters",
        "generate_audio",
        "seed",
    ):
        value = getattr(manual, field_name)
        if value not in (None, "", [], {}):
            setattr(merged, field_name, value)
    merged.source = "manual+live" if live.source == "live" else "manual"
    return merged
