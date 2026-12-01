from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

from app.compose import collect_reference_images, compose_prompt, pick_seed
from app.consistency import ConsistencyStore
from app.db import Database, dump_params, utcnow
from app.errors import AtelierError, MissingApiKey, SpendCapExceeded, ValidationFailed
from app.gallery import Gallery
from app.images import normalize_image_ref
from app.paths import Paths
from app.providers.registry import ProviderRegistry
from app.schemas import CostEstimate, GenerateRequest, JobRecord, VideoModel
from app.settings_store import SettingsStore
from app.validation import validate_request

_SLUG = re.compile(r"[^a-zA-Z0-9]+")


class JobService:
    def __init__(
        self,
        paths: Paths,
        db: Database,
        registry: ProviderRegistry,
        settings: SettingsStore,
        gallery: Gallery | None = None,
        consistency: ConsistencyStore | None = None,
    ) -> None:
        self.paths = paths
        self.db = db
        self.registry = registry
        self.settings = settings
        self.gallery = gallery
        self.consistency = consistency

    async def prepare_request(self, payload: dict[str, Any]) -> tuple[GenerateRequest, VideoModel, CostEstimate]:
        provider_id = (payload.get("provider") or self.settings.current.default_provider or "openrouter").strip()
        model_id = (payload.get("model") or "").strip()
        if not model_id:
            raise ValidationFailed("Choose a model.")
        character = None
        style = None
        if self.consistency:
            if payload.get("character_id"):
                character = self.consistency.resolve_character(
                    str(payload["character_id"]), str(payload["project"]) if payload.get("project") else None
                )
            style = self.consistency.resolve_style_for(character, payload.get("style_id"))
        prompt = compose_prompt((payload.get("prompt") or "").strip(), character=character, style=style)
        first_frame = normalize_image_ref(payload.get("first_frame"))
        last_frame = normalize_image_ref(payload.get("last_frame"))
        if payload.get("first_frame_asset_id") and self.gallery:
            first_frame = self.gallery.data_url(self.gallery.get(str(payload["first_frame_asset_id"])))
        if payload.get("last_frame_asset_id") and self.gallery:
            last_frame = self.gallery.data_url(self.gallery.get(str(payload["last_frame_asset_id"])))
        refs_raw = payload.get("style_references") or payload.get("input_references") or []
        if isinstance(refs_raw, str):
            refs_raw = [refs_raw]
        style_references = [normalize_image_ref(item) for item in refs_raw]
        style_references = [item for item in style_references if item]
        for asset_id in payload.get("reference_asset_ids") or []:
            if self.gallery:
                style_references.append(self.gallery.data_url(self.gallery.get(str(asset_id))))
        extra_refs = collect_reference_images(character=character, style=style, extra=[])
        style_references = extra_refs + style_references
        request = GenerateRequest(
            provider=provider_id,
            model=model_id,
            prompt=prompt,
            duration=_as_int(payload.get("duration")),
            resolution=_clean_str(payload.get("resolution")),
            aspect_ratio=_clean_str(payload.get("aspect_ratio")),
            size=_clean_str(payload.get("size")),
            generate_audio=_as_bool(payload.get("generate_audio")),
            seed=pick_seed(payload.get("seed"), character.seed if character else None, style.seed if style else None),
            first_frame=first_frame,
            last_frame=last_frame,
            style_references=style_references,
            provider_options=payload.get("provider_options") if isinstance(payload.get("provider_options"), dict) else None,
            character_id=character.id if character else None,
            style_id=style.id if style else None,
            first_frame_asset_id=_clean_str(payload.get("first_frame_asset_id")),
            last_frame_asset_id=_clean_str(payload.get("last_frame_asset_id")),
        )
        model = await self.registry.resolve_model(provider_id, model_id)
        validate_request(model, request)
        provider = self.registry.get(provider_id)
        estimate = provider.estimate_cost(model, request)
        return request, model, estimate

    def enforce_spend_caps(self, estimate: CostEstimate) -> None:
        settings = self.settings.current
        per_job = settings.per_job_spend_cap_usd
        daily = settings.daily_spend_cap_usd
        if per_job is not None:
            if not estimate.known:
                if settings.block_unknown_cost_when_capped:
                    raise SpendCapExceeded(
                        "A per-job spend cap is set, but this model's price cannot be estimated "
                        "(unknown SKU). Unset the cap, or pick a model with estimable pricing_skus."
                    )
            elif estimate.amount_usd is not None and estimate.amount_usd > float(per_job):
                raise SpendCapExceeded(
                    f"Estimated ${estimate.amount_usd:.4f} exceeds the per-job cap of ${float(per_job):.4f}."
                )
        if daily is not None:
            spent = self.db.daily_spend_usd()
            remaining = float(daily) - spent
            if remaining <= 0:
                raise SpendCapExceeded(
                    f"Daily spend cap of ${float(daily):.4f} already reached (spent ${spent:.4f} today)."
                )
            if estimate.known and estimate.amount_usd is not None and estimate.amount_usd > remaining:
                raise SpendCapExceeded(
                    f"Estimated ${estimate.amount_usd:.4f} would exceed today's remaining cap "
                    f"(${remaining:.4f} of ${float(daily):.4f})."
                )

    async def submit(self, payload: dict[str, Any], *, parent_job_id: str | None = None) -> JobRecord:
        request, model, estimate = await self.prepare_request(payload)
        self.enforce_spend_caps(estimate)
        provider = self.registry.get(request.provider)
        if not provider.has_key():
            raise MissingApiKey(request.provider)
        job_id = uuid.uuid4().hex[:12]
        # Own Modal GPU (e.g. modal-ltx): the shared monthly Modal limit applies before submitting.
        from app import modal_budget

        budget_entry = None
        server = modal_budget.server_for(getattr(provider, "base_url", "") or "")
        if server:
            seconds = 90 + 25 * float(request.duration or 5)
            try:
                budget_entry = modal_budget.start(server, seconds, app="atelier", ref=job_id)
            except modal_budget.BudgetExceeded as exc:
                raise SpendCapExceeded(str(exc)) from exc
        media = self._persist_media(job_id, request)
        params = request.to_public_dict()
        params.update(media)
        job = JobRecord(
            id=job_id,
            provider=request.provider,
            model=request.model,
            prompt=request.prompt,
            status="queued",
            params_json=dump_params(params),
            estimated_cost=estimate.amount_usd,
            estimated_known=1 if estimate.known else 0,
            parent_job_id=parent_job_id,
            extra_json=json.dumps(
                {
                    "estimate": estimate.to_dict(),
                    "model_name": model.name,
                    "modal_budget_entry": budget_entry,
                }
            ),
        )
        self.db.insert_job(job)
        try:
            result = await provider.submit(request)
        except Exception as exc:
            self.db.update_job(
                job_id,
                status="failed",
                error_message=str(exc),
                completed_at=utcnow(),
            )
            modal_budget.finish(budget_entry)
            raise
        extra = json.loads(job.extra_json)
        extra["submit"] = {k: v for k, v in result.raw.items() if k != "urls"}
        extra["generation_id"] = result.raw.get("generation_id")
        self.db.update_job(
            job_id,
            status=result.status or "pending",
            remote_job_id=result.remote_id,
            polling_url=result.polling_url,
            extra_json=json.dumps(extra),
        )
        updated = self.db.get_job(job_id)
        assert updated is not None
        return updated

    async def retry(self, job_id: str) -> JobRecord:
        original = self.db.get_job(job_id)
        if not original:
            raise AtelierError("Job not found.", code="not_found", status_code=404)
        params = json.loads(original.params_json)
        payload = {
            "provider": original.provider,
            "model": original.model,
            "prompt": original.prompt,
            **params,
        }
        return await self.submit(payload, parent_job_id=original.id)

    async def cancel(self, job_id: str) -> JobRecord:
        job = self.db.get_job(job_id)
        if not job:
            raise AtelierError("Job not found.", code="not_found", status_code=404)
        if job.status in {"completed", "failed", "cancelled", "expired"}:
            return job
        provider = self.registry.get(job.provider)
        if job.remote_job_id:
            result = await provider.cancel(remote_id=job.remote_job_id, polling_url=job.polling_url)
            if result.ok:
                updated = self.db.update_job(
                    job_id,
                    status=result.status or "cancelled",
                    error_message=result.message,
                    completed_at=utcnow(),
                )
                assert updated
                return updated
            if not result.supported:
                updated = self.db.update_job(
                    job_id,
                    status="cancelled",
                    error_message=(
                        result.message
                        + " Local polling stopped; the remote job may still finish and bill."
                    ),
                    completed_at=utcnow(),
                )
                assert updated
                return updated
            raise AtelierError(result.message or "Cancel failed.", code="cancel_failed", status_code=502)
        updated = self.db.update_job(
            job_id,
            status="cancelled",
            error_message="Cancelled before a remote job id was assigned.",
            completed_at=utcnow(),
        )
        assert updated
        return updated

    def _persist_media(self, job_id: str, request: GenerateRequest) -> dict[str, Any]:
        folder = self.paths.data_dir / "uploads" / job_id
        saved: dict[str, Any] = {}
        first = _write_image(folder, "first_frame", request.first_frame)
        last = _write_image(folder, "last_frame", request.last_frame)
        refs = []
        for index, ref in enumerate(request.style_references):
            path = _write_image(folder, f"style_{index}", ref)
            if path:
                refs.append(path)
        if first:
            saved["first_frame"] = first
        if last:
            saved["last_frame"] = last
        if refs:
            saved["style_references"] = refs
        return saved

    def output_path_for(self, job: JobRecord) -> Path:
        stamp = (job.created_at or utcnow()).replace(":", "").replace("-", "")[:15]
        model_slug = _SLUG.sub("-", job.model).strip("-")[:40]
        name = f"{stamp}_{model_slug}_{job.id}.mp4"
        return self.settings.output_dir() / name


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _write_image(folder: Path, name: str, value: str | None) -> str | None:
    if not value:
        return None
    if value.startswith("http://") or value.startswith("https://"):
        return value
    if not value.startswith("data:"):
        return value
    folder.mkdir(parents=True, exist_ok=True)
    header, _, payload = value.partition(",")
    ext = "png"
    if "jpeg" in header or "jpg" in header:
        ext = "jpg"
    elif "webp" in header:
        ext = "webp"
    path = folder / f"{name}.{ext}"
    import base64

    path.write_bytes(base64.b64decode(payload))
    return str(path)


def _as_bool(value: Any) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return bool(value)
