from __future__ import annotations

import json
import uuid
from typing import Any

from app.compose import collect_reference_images, compose_prompt, parse_size, pick_seed, size_from_aspect
from app.consistency import ConsistencyStore
from app.db import Database, dump_params, utcnow
from app.errors import MissingApiKey, ValidationFailed
from app.gallery import Gallery
from app.images import normalize_image_ref
from app.paths import Paths
from app.projects import slugify
from app.providers.image_registry import ImageRegistry
from app.schemas import CostEstimate, ImageGenerateRequest, ImageModel, JobRecord
from app.service import JobService
from app.settings_store import SettingsStore
from app.validation import validate_image_request


class ImageService:
    def __init__(
        self,
        paths: Paths,
        db: Database,
        registry: ImageRegistry,
        settings: SettingsStore,
        gallery: Gallery,
        consistency: ConsistencyStore,
        jobs: JobService,
    ) -> None:
        self.paths = paths
        self.db = db
        self.registry = registry
        self.settings = settings
        self.gallery = gallery
        self.consistency = consistency
        self.jobs = jobs

    async def prepare(self, payload: dict[str, Any]) -> tuple[ImageGenerateRequest, ImageModel, CostEstimate]:
        provider_id = (payload.get("provider") or self.settings.current.default_image_provider or "comfyui").strip()
        model_id = (payload.get("model") or "").strip()
        if not model_id and provider_id == self.settings.current.default_image_provider:
            model_id = (self.settings.current.default_image_model or "").strip()
        if not model_id:
            raise ValidationFailed("Choose an image model.")
        character = None
        project = slugify(str(payload["project"])) if payload.get("project") else None
        if payload.get("character_id"):
            character = self.consistency.resolve_character(str(payload["character_id"]), project)
        style = self.consistency.resolve_style_for(character, payload.get("style_id"))
        prompt = compose_prompt(str(payload.get("prompt") or ""), character=character, style=style)
        extras = payload.get("input_images") or payload.get("style_references") or []
        if isinstance(extras, str):
            extras = [extras]
        extras = [normalize_image_ref(item) for item in extras]
        extras = [item for item in extras if item]
        for asset_id in payload.get("reference_asset_ids") or []:
            extras.append(self.gallery.data_url(self.gallery.get(str(asset_id))))
        model = await self.registry.resolve_model(provider_id, model_id)
        # A model that cannot take reference photos ignores the character's photos (the UI explains this)
        # instead of rejecting the request; photos the user attached explicitly still fail validation.
        if model.input_images is False:
            input_images = list(extras)
        else:
            # Models whose reference is the character's face do not take style photos as references.
            ref_style = None if model.extra.get("reference_scope") == "character" else style
            input_images = collect_reference_images(character=character, style=ref_style, extra=extras)
        negative = _clean(payload.get("negative_prompt"))
        if negative and model.negative_prompt is False and payload.get("negative_prompt_optional"):
            # A built-in default (Montage's), not the person's own words: the model goes without the field.
            # Cloud models read plain language, so it goes into the prompt (cleaner stills in the
            # Nov 2026 Seedream test); local flux tends to draw what a prompt names, so it gets nothing.
            if provider_id != "comfyui":
                prompt = f"{prompt.rstrip().rstrip('.')}. Avoid: {negative.rstrip('.')}."
            negative = None
        n = int(payload.get("n") or payload.get("count") or 1)
        width, height = parse_size(payload.get("size"))
        if width is None:
            width, height = size_from_aspect(payload.get("aspect_ratio"))
        request = ImageGenerateRequest(
            provider=provider_id,
            model=model_id,
            prompt=prompt,
            negative_prompt=negative,
            n=n,
            aspect_ratio=_clean(payload.get("aspect_ratio")),
            size=_clean(payload.get("size")),
            resolution=_clean(payload.get("resolution")),
            seed=pick_seed(payload.get("seed"), character.seed if character else None, style.seed if style else None),
            input_images=input_images,
            provider_options=payload.get("provider_options") if isinstance(payload.get("provider_options"), dict) else None,
            character_id=character.id if character else None,
            style_id=style.id if style else None,
            width=width,
            height=height,
            project=project,
        )
        validate_image_request(model, request)
        provider = self.registry.get(provider_id)
        estimate = provider.estimate_cost(model, request)
        return request, model, estimate

    async def generate(self, payload: dict[str, Any]) -> dict[str, Any]:
        request, model, estimate = await self.prepare(payload)
        self.jobs.enforce_spend_caps(estimate)
        provider = self.registry.get(request.provider)
        if not provider.has_key():
            raise MissingApiKey(request.provider)
        job_id = uuid.uuid4().hex[:12]
        job = JobRecord(
            id=job_id,
            provider=request.provider,
            model=request.model,
            prompt=request.prompt,
            status="in_progress",
            params_json=dump_params(request.to_public_dict()),
            estimated_cost=estimate.amount_usd,
            estimated_known=1 if estimate.known else 0,
            extra_json=json.dumps({"estimate": estimate.to_dict(), "model_name": model.name}),
            kind="image",
        )
        self.db.insert_job(job)
        try:
            result = await provider.generate(request)
        except Exception as exc:
            self.db.update_job(
                job_id,
                status="failed",
                error_message=str(exc),
                completed_at=utcnow(),
            )
            raise
        assets = []
        for index, image in enumerate(result.images):
            title = f"{model.name} {index + 1}"
            asset = self.gallery.ingest_bytes(
                image.data,
                kind="image",
                mime=image.mime,
                title=title,
                prompt=request.prompt,
                model=request.model,
                provider=request.provider,
                seed=image.seed if image.seed is not None else request.seed,
                character_id=request.character_id,
                style_id=request.style_id,
                cost=(result.cost_usd / len(result.images)) if result.cost_usd is not None else None,
                tags=_tags_for(request),
                source="generated",
                job_id=job_id,
            )
            assets.append(asset)
        output_path = assets[0].path if assets else None
        extra = json.loads(job.extra_json)
        extra["asset_ids"] = [a.id for a in assets]
        extra["image_count"] = len(assets)
        extra["generate"] = {k: v for k, v in (result.raw or {}).items() if k not in {"data", "images", "choices"}}
        updated = self.db.update_job(
            job_id,
            status="completed",
            actual_cost=result.cost_usd,
            output_path=output_path,
            completed_at=utcnow(),
            extra_json=json.dumps(extra),
        )
        return {
            "job": updated.to_public_dict() if updated else job.to_public_dict(),
            "assets": [a.to_public_dict() for a in assets],
            "estimate": estimate.to_dict(),
            "actual_cost": result.cost_usd,
        }


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _tags_for(request: ImageGenerateRequest) -> list[str]:
    tags = ["generated", "image"]
    if request.character_id:
        tags.append(f"character:{request.character_id}")
    if request.style_id:
        tags.append(f"style:{request.style_id}")
    if request.project:
        tags.append(f"project:{request.project}")
    return tags
