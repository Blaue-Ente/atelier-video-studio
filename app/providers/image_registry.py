from __future__ import annotations

from typing import Any

from app.errors import AtelierError
from app.paths import Paths
from app.providers.comfyui import ComfyUIImageProvider
from app.providers.generic_http_image import build_image_providers
from app.providers.openrouter_images import OpenRouterImageProvider
from app.schemas import ImageModel
from app.secrets import SecretStore


class ImageRegistry:
    def __init__(
        self,
        paths: Paths,
        secrets: SecretStore,
        *,
        extra_providers: list[Any] | None = None,
        skip_disk_providers: bool = False,
        include_openrouter: bool = True,
    ) -> None:
        self.paths = paths
        self.secrets = secrets
        self._providers: dict[str, Any] = {}
        if include_openrouter:
            self.register(OpenRouterImageProvider(secrets, paths.cache_dir))
        self.register(ComfyUIImageProvider())
        if not skip_disk_providers:
            for provider in build_image_providers(
                paths.bundled_providers_dir,
                paths.providers_dir,
                secrets,
                paths.cache_dir,
            ):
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
                f"Unknown image provider '{provider_id}'. Available: {', '.join(self.ids()) or '(none)'}",
                code="unknown_provider",
                status_code=404,
            ) from exc

    def ids(self) -> list[str]:
        return list(self._providers.keys())

    def list_public(self) -> list[dict]:
        return [provider.public_info() for provider in self._providers.values()]

    async def list_models(self, provider_id: str | None = None, *, force_refresh: bool = False) -> list[ImageModel]:
        targets = [self.get(provider_id)] if provider_id else list(self._providers.values())
        models: list[ImageModel] = []
        errors: dict[str, str] = {}
        for provider in targets:
            try:
                found = await provider.list_models(force_refresh=force_refresh)
            except Exception as exc:  # noqa: BLE001
                errors[provider.id] = str(exc)
                found = []
            models.extend(found)
        if errors:
            for model in models:
                model.extra.setdefault("provider_errors", errors)
        return models

    async def resolve_model(self, provider_id: str, model_id: str) -> ImageModel:
        provider = self.get(provider_id)
        model = await provider.get_model(model_id)
        if model:
            return model
        raise AtelierError(
            f"Image model '{model_id}' is not in the {provider_id} catalogue. Refresh models after adding a key.",
            code="unknown_model",
            status_code=404,
        )
