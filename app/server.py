from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.errors import AtelierError, ValidationFailed
from app.folder import open_folder
from app.montage import parse_candidates
from app.storyboard import follow_reuse
from app.assist.client import require_assist, suggest
from app.characters.generator import generate_portraits, generate_profile
from app.characters.views import VIEW_MODEL, VIEW_PROVIDER, generate_views
from app.image_capabilities import reference_note
from app.images import sniff_image_mime
from app.providers.registry import delete_manual_model, save_manual_model
from app.runtime import Runtime, build_runtime
from app.schemas import VideoModel
from app.redact import mask_key

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(
    runtime: Runtime | None = None,
    *,
    start_worker: bool = True,
    extra_providers=None,
    extra_image_providers=None,
    skip_disk_providers: bool = False,
    include_openrouter: bool = True,
    include_fal: bool = True,
    extra_tts=None,
    ffmpeg_runner=None,
    polish_fn=None,
) -> FastAPI:
    rt = runtime

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal rt
        if rt is None:
            rt = build_runtime(
                extra_providers=extra_providers,
                extra_image_providers=extra_image_providers,
                skip_disk_providers=skip_disk_providers,
                include_openrouter=include_openrouter,
                include_fal=include_fal,
                extra_tts=extra_tts,
                ffmpeg_runner=ffmpeg_runner,
                polish_fn=polish_fn,
            )
        app.state.rt = rt
        if start_worker:
            rt.worker.start()
        try:
            yield
        finally:
            if start_worker:
                await rt.worker.stop()

    app = FastAPI(title="Atelier", docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def block_foreign_origins(request: Request, call_next):
        # A web page open in the browser can POST to this local API. Browsers always send an Origin
        # on such requests, so reject state changes whose Origin is not this machine. CLI/scripts send none.
        origin = request.headers.get("origin")
        if origin and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            allowed = {"127.0.0.1", "localhost", "[::1]"}
            configured = os.environ.get("ATELIER_HOST", "").strip()
            if configured:
                allowed.add(configured)
            if (urlparse(origin).hostname or "") not in allowed and urlparse(origin).netloc.split(":")[0] not in allowed:
                return JSONResponse(status_code=403, content={"detail": "Cross-origin request blocked."})
        return await call_next(request)

    @app.exception_handler(AtelierError)
    async def atelier_error_handler(_request: Request, exc: AtelierError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        current = _rt(request)
        return {
            "ok": True,
            "bind_note": "This server is intended for 127.0.0.1. Do not expose it to the internet.",
            "providers": current.registry.ids(),
            "image_providers": current.image_registry.ids(),
            "output_dir": str(current.settings.output_dir()),
            "ffmpeg_available": current.ffmpeg.available(),
            "ffmpeg": current.ffmpeg.public_info(),
            "tts": current.tts.list_public(),
        }

    @app.get("/api/providers")
    async def providers(request: Request, modality: str | None = None) -> dict[str, Any]:
        current = _rt(request)
        if modality == "image":
            return {"providers": current.image_registry.list_public()}
        return {
            "providers": current.registry.list_public(),
            "image_providers": current.image_registry.list_public(),
        }

    @app.get("/api/models")
    async def models(
        request: Request,
        provider: str | None = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        current = _rt(request)
        items = await current.registry.list_models(provider, force_refresh=refresh)
        return {"models": [m.to_dict() for m in items], "cached": not refresh}

    @app.post("/api/estimate")
    async def estimate(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        gen, model, cost = await current.service.prepare_request(payload)
        return {
            "model": model.to_dict(),
            "request": gen.to_public_dict(),
            "estimate": cost.to_dict(),
        }

    @app.post("/api/jobs")
    async def create_job(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        job = await current.service.submit(payload)
        return {"job": job.to_public_dict()}

    @app.get("/api/jobs")
    async def list_jobs(request: Request, status: str | None = None, limit: int = 200) -> dict[str, Any]:
        current = _rt(request)
        jobs = current.db.list_jobs(status=status, limit=min(limit, 500))
        return {"jobs": [j.to_public_dict() for j in jobs]}

    @app.get("/api/jobs/{job_id}")
    async def get_job(request: Request, job_id: str) -> dict[str, Any]:
        current = _rt(request)
        job = current.db.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return {"job": job.to_public_dict()}

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel_job(request: Request, job_id: str) -> dict[str, Any]:
        current = _rt(request)
        job = await current.service.cancel(job_id)
        return {"job": job.to_public_dict()}

    @app.post("/api/jobs/{job_id}/retry")
    async def retry_job(request: Request, job_id: str) -> dict[str, Any]:
        current = _rt(request)
        job = await current.service.retry(job_id)
        return {"job": job.to_public_dict()}

    @app.get("/api/jobs/{job_id}/video")
    async def video(request: Request, job_id: str):
        current = _rt(request)
        job = current.db.get_job(job_id)
        if not job or not job.output_path:
            raise HTTPException(status_code=404, detail="Video not available")
        path = Path(job.output_path)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Video file missing on disk")
        return FileResponse(path, media_type="video/mp4")

    @app.get("/api/jobs/{job_id}/download")
    async def download(request: Request, job_id: str):
        current = _rt(request)
        job = current.db.get_job(job_id)
        if not job or not job.output_path:
            raise HTTPException(status_code=404, detail="Video not available")
        path = Path(job.output_path)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Video file missing on disk")
        return FileResponse(path, media_type="video/mp4", filename=path.name)

    @app.post("/api/jobs/{job_id}/open-folder")
    async def open_job_folder(request: Request, job_id: str) -> dict[str, Any]:
        current = _rt(request)
        job = current.db.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        target = Path(job.output_path) if job.output_path else current.settings.output_dir()
        open_folder(target)
        return {"ok": True, "path": str(target)}

    @app.get("/api/spend")
    async def spend(request: Request) -> dict[str, Any]:
        current = _rt(request)
        today = current.db.daily_spend_usd()
        settings = current.settings.current
        return {
            "today_usd": today,
            "per_job_cap_usd": settings.per_job_spend_cap_usd,
            "daily_cap_usd": settings.daily_spend_cap_usd,
        }

    @app.get("/api/modal/budget")
    async def modal_budget_status() -> dict[str, Any]:
        """This month's Modal GPU spending, shared with MeloForge, against the monthly limit."""
        from app import modal_budget

        return modal_budget.status()

    @app.get("/api/settings")
    async def get_settings(request: Request) -> dict[str, Any]:
        current = _rt(request)
        settings = current.settings.current.to_dict()
        return {
            "settings": settings,
            "keys": current.secrets.masked(),
            "keys_present": current.secrets.present(),
            "data_dir": str(current.paths.data_dir),
            "output_dir": str(current.settings.output_dir()),
        }

    @app.put("/api/settings")
    async def put_settings(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        allowed = {
            "output_dir",
            "publish_dir",
            "default_provider",
            "default_model",
            "default_image_provider",
            "default_image_model",
            "ai_assist_enabled",
            "assist_model",
            "writer_tiers",
            "writer_default_tier",
            "writer_plan_boost",
            "per_job_spend_cap_usd",
            "daily_spend_cap_usd",
            "poll_interval_seconds",
            "poll_max_interval_seconds",
            "job_timeout_seconds",
            "block_unknown_cost_when_capped",
        }
        patch = {k: payload[k] for k in allowed if k in payload}
        from app.settings_store import WRITER_TIERS

        if "publish_dir" in patch:
            folder = str(patch["publish_dir"] or "").strip()
            if folder and not Path(folder).expanduser().is_absolute():
                raise ValidationFailed("Папката за публикуване трябва да е пълен път (с буква на диска).")
            patch["publish_dir"] = folder
        if "writer_default_tier" in patch and patch["writer_default_tier"] not in WRITER_TIERS:
            raise ValidationFailed("Непознато ниво на сценариста.")
        if "writer_tiers" in patch and not isinstance(patch["writer_tiers"], dict):
            raise ValidationFailed("Нивата трябва да са обект {ниво: модел}.")
        updated = current.settings.update(patch)
        return {"settings": updated.to_dict()}

    @app.put("/api/settings/keys")
    async def put_key(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        provider_id = str(payload.get("provider") or "").strip()
        api_key = payload.get("api_key")
        if not provider_id:
            raise HTTPException(status_code=400, detail="provider is required")
        current.secrets.set(provider_id, api_key)
        return {
            "ok": True,
            "provider": provider_id,
            "masked": mask_key(current.secrets.get(provider_id)),
            "present": bool(current.secrets.get(provider_id)),
        }

    @app.delete("/api/settings/keys/{provider_id}")
    async def delete_key(request: Request, provider_id: str) -> dict[str, Any]:
        current = _rt(request)
        current.secrets.set(provider_id, None)
        return {"ok": True, "provider": provider_id}

    @app.post("/api/models/manual")
    async def add_manual_model(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        if not payload.get("id") or not payload.get("provider"):
            raise HTTPException(status_code=400, detail="provider and id are required")
        model = VideoModel.from_dict(payload)
        model.source = "manual"
        save_manual_model(current.paths, model)
        return {"model": model.to_dict()}

    @app.delete("/api/models/manual/{provider_id}/{model_id}")
    async def remove_manual_model(request: Request, provider_id: str, model_id: str) -> dict[str, Any]:
        current = _rt(request)
        deleted = delete_manual_model(current.paths, provider_id, model_id)
        return {"ok": deleted}

    @app.get("/api/image-models")
    async def image_models(
        request: Request,
        provider: str | None = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        current = _rt(request)
        items = await current.image_registry.list_models(provider, force_refresh=refresh)
        return {"models": [m.to_dict() for m in items], "cached": not refresh}

    @app.post("/api/assist/suggest")
    async def assist_suggest(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        require_assist(current.settings.current.ai_assist_enabled, current.settings.current.assist_model)
        text = await suggest(
            str(payload.get("field") or ""),
            str(payload.get("text") or ""),
            payload.get("context") or {},
            model=current.settings.current.assist_model,
            llm=current.montage.llm,
        )
        return {"suggestion": text}

    @app.post("/api/images/estimate")
    async def estimate_image(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        gen, model, cost = await current.image_service.prepare(payload)
        has_refs = bool(gen.character_id and current.consistency.get_character(gen.character_id).image_paths)
        return {
            "model": model.to_dict(),
            "request": gen.to_public_dict(),
            "estimate": cost.to_dict(),
            "reference_note": reference_note(model, has_refs),
        }

    @app.post("/api/images")
    async def create_image(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        return await current.image_service.generate(payload)

    @app.get("/api/assets")
    async def list_assets(
        request: Request,
        kind: str | None = None,
        tag: str | None = None,
        character_id: str | None = None,
        style_id: str | None = None,
        q: str | None = Query(default=None),
        limit: int = 200,
    ) -> dict[str, Any]:
        current = _rt(request)
        items = current.gallery.list(
            kind=kind,
            tag=tag,
            character_id=character_id,
            style_id=style_id,
            query=q,
            limit=min(limit, 500),
        )
        return {"assets": [a.to_public_dict() for a in items]}

    @app.get("/api/assets/{asset_id}")
    async def get_asset(request: Request, asset_id: str) -> dict[str, Any]:
        current = _rt(request)
        return {"asset": current.gallery.get(asset_id).to_public_dict()}

    @app.get("/api/assets/{asset_id}/file")
    async def asset_file(request: Request, asset_id: str):
        current = _rt(request)
        asset = current.gallery.get(asset_id)
        path = Path(asset.path)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Asset file missing on disk")
        if asset.kind == "video":
            mime = "video/mp4"
        elif asset.kind == "audio":
            mime = "audio/wav"
        else:
            mime = sniff_image_mime(path.read_bytes())
        return FileResponse(path, media_type=mime)

    @app.get("/api/assets/{asset_id}/download")
    async def asset_download(request: Request, asset_id: str):
        current = _rt(request)
        asset = current.gallery.get(asset_id)
        path = Path(asset.path)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Asset file missing on disk")
        return FileResponse(path, filename=path.name)

    @app.patch("/api/assets/{asset_id}")
    async def patch_asset(request: Request, asset_id: str) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        updated = current.gallery.update(
            asset_id,
            title=payload.get("title"),
            tags=payload.get("tags"),
        )
        return {"asset": updated.to_public_dict()}

    @app.delete("/api/assets/{asset_id}")
    async def delete_asset(request: Request, asset_id: str) -> dict[str, Any]:
        current = _rt(request)
        current.gallery.delete(asset_id)
        return {"ok": True}

    @app.post("/api/assets/upload")
    async def upload_asset(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        data_url = payload.get("data_url") or payload.get("image")
        if not data_url:
            raise HTTPException(status_code=400, detail="data_url is required")
        asset = current.gallery.upload_data_url(
            str(data_url),
            title=str(payload.get("title") or payload.get("filename") or ""),
            tags=list(payload.get("tags") or ["upload"]),
            kind=payload.get("kind"),
        )
        return {"asset": asset.to_public_dict()}

    @app.get("/api/characters")
    async def list_characters(request: Request) -> dict[str, Any]:
        current = _rt(request)
        return {"characters": [c.to_public_dict() for c in current.consistency.list_characters()]}

    @app.get("/api/singers")
    async def list_singers(request: Request) -> dict[str, Any]:
        """The singer library (characters with profile.singer), also read by MeloForge."""
        singers = []
        for entity in _rt(request).consistency.list_singers():
            public = entity.to_public_dict()
            singers.append({"id": entity.id, "name": entity.name, "voice": entity.profile.get("voice") or "",
                            "description": entity.description,
                            "portrait_url": public["image_urls"][0] if public["image_urls"] else None,
                            "has_refs": bool(entity.image_paths)})
        return {"singers": singers}

    @app.post("/api/characters")
    async def save_character(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        entity = current.consistency.save_character(payload)
        return {"character": entity.to_public_dict()}

    @app.post("/api/characters/generate")
    async def generate_character(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        style_id = str(payload.get("style_id") or "").strip() or None
        if style_id:
            current.consistency.get_style(style_id)  # 404 before spending time on the model
        require_assist(current.settings.current.ai_assist_enabled, current.settings.current.assist_model)
        profile = await generate_profile(
            str(payload.get("prompt") or ""),
            model=current.settings.current.assist_model,
            llm=current.montage.llm,
        )
        entity = current.consistency.save_character(
            {
                "id": current.consistency.unique_character_id(profile.name),
                "name": profile.name,
                "description": profile.description,
                "profile": {**profile.model_dump(), **({"style_id": style_id} if style_id else {})},
            }
        )
        return {"character": entity.to_public_dict()}

    @app.post("/api/characters/{entity_id}/portraits")
    async def character_portraits(request: Request, entity_id: str) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        try:
            count = int(payload.get("count") or 3)
        except (TypeError, ValueError) as exc:
            raise ValidationFailed("Броят портрети трябва да е число.") from exc
        result = await generate_portraits(
            entity_id,
            count=count,
            confirm=bool(payload.get("confirm")),
            images=current.image_service,
        )
        entity = current.consistency.get_character(entity_id)
        return {**result, "character": entity.to_public_dict()}

    @app.post("/api/characters/{entity_id}/views/generate")
    async def character_views_generate(request: Request, entity_id: str) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        try:
            base_index = int(payload.get("base_index") or 0)
            seeds = int(payload.get("seeds") or 2)
        except (TypeError, ValueError) as exc:
            raise ValidationFailed("Номерът на снимката и броят варианти трябва да са числа.") from exc
        errors: list[str] = []
        views = await generate_views(
            current.image_service,
            entity_id,
            base_index=base_index,
            outfit=str(payload.get("outfit") or "default"),
            views=payload.get("views") or None,
            seeds=max(1, min(seeds, 3)),
            provider=str(payload.get("provider") or VIEW_PROVIDER),
            model=str(payload.get("model") or VIEW_MODEL),
            errors=errors,
        )
        return {"views": views, "errors": errors}

    @app.delete("/api/characters/{entity_id}")
    async def delete_character(request: Request, entity_id: str) -> dict[str, Any]:
        current = _rt(request)
        current.consistency.delete_character(entity_id)
        return {"ok": True}

    @app.post("/api/characters/{entity_id}/images")
    async def add_character_image(request: Request, entity_id: str) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        entity = current.consistency.add_image("character", entity_id, str(payload.get("data_url") or ""))
        return {"character": entity.to_public_dict()}

    @app.get("/api/styles")
    async def list_styles(request: Request) -> dict[str, Any]:
        current = _rt(request)
        return {"styles": [s.to_public_dict() for s in current.consistency.list_styles()]}

    @app.post("/api/styles")
    async def save_style(request: Request) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        entity = current.consistency.save_style(payload)
        return {"style": entity.to_public_dict()}

    @app.delete("/api/styles/{entity_id}")
    async def delete_style(request: Request, entity_id: str) -> dict[str, Any]:
        current = _rt(request)
        current.consistency.delete_style(entity_id)
        return {"ok": True}

    @app.post("/api/characters/{entity_id}/references")
    async def add_character_references(request: Request, entity_id: str) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        gallery = current.image_service.gallery
        entity = current.consistency.get_character(entity_id)
        view = payload.get("view") or None
        outfit = payload.get("outfit") or None
        for asset_id in payload.get("asset_ids") or []:
            entity = current.consistency.add_image(
                "character", entity_id, gallery.data_url(gallery.get(str(asset_id))), view=view, outfit=outfit
            )
        return {"character": entity.to_public_dict()}

    @app.patch("/api/characters/{entity_id}/images/{index}")
    async def tag_character_image(request: Request, entity_id: str, index: int) -> dict[str, Any]:
        payload = await request.json()
        entity = _rt(request).consistency.tag_image(
            "character", entity_id, index,
            view=str(payload.get("view") or ""), outfit=str(payload.get("outfit") or ""),
        )
        return {"character": entity.to_public_dict()}

    @app.delete("/api/characters/{entity_id}/images/{index}")
    async def remove_character_image(request: Request, entity_id: str, index: int) -> dict[str, Any]:
        entity = _rt(request).consistency.remove_image("character", entity_id, index)
        return {"character": entity.to_public_dict()}

    @app.delete("/api/styles/{entity_id}/images/{index}")
    async def remove_style_image(request: Request, entity_id: str, index: int) -> dict[str, Any]:
        entity = _rt(request).consistency.remove_image("style", entity_id, index)
        return {"style": entity.to_public_dict()}

    @app.post("/api/styles/{entity_id}/images")
    async def add_style_image(request: Request, entity_id: str) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        entity = current.consistency.add_image("style", entity_id, str(payload.get("data_url") or ""))
        return {"style": entity.to_public_dict()}

    @app.get("/api/consistency/{kind}/{entity_id}/images/{index}")
    async def consistency_image(request: Request, kind: str, entity_id: str, index: int):
        current = _rt(request)
        if kind in {"character", "characters"}:
            entity = current.consistency.get_character(entity_id)
        elif kind in {"style", "styles"}:
            entity = current.consistency.get_style(entity_id)
        else:
            raise HTTPException(status_code=404, detail="Unknown consistency kind")
        if index < 0 or index >= len(entity.image_paths):
            raise HTTPException(status_code=404, detail="Reference image not found")
        path = Path(entity.image_paths[index])
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Reference image missing on disk")
        return FileResponse(path, media_type=sniff_image_mime(path.read_bytes()))

    # ---------- Writers room: series written from one idea ----------

    @app.get("/api/writing-formats")
    async def writing_formats(request: Request) -> dict[str, Any]:
        from app.writers.formats import list_formats

        return {"formats": [f.model_dump() for f in list_formats(_rt(request).paths)]}

    @app.get("/api/writer-tiers")
    async def writer_tiers(request: Request) -> dict[str, Any]:
        from app.writers.api import tiers_payload

        return tiers_payload(_rt(request))

    @app.get("/api/model-catalog")
    async def model_catalog(request: Request) -> dict[str, Any]:
        cached = _rt(request).model_catalog.load()
        return cached or {"fetched_at": None, "models": []}

    @app.post("/api/model-catalog/refresh")
    async def refresh_model_catalog(request: Request) -> dict[str, Any]:
        from app.writers.api import tiers_payload

        current = _rt(request)
        data = await current.model_catalog.refresh()
        return {**tiers_payload(current), "models": data["models"]}

    @app.get("/api/series")
    async def list_series(request: Request) -> dict[str, Any]:
        return {"series": _rt(request).series_runner.list()}

    @app.post("/api/series")
    async def create_series_api(request: Request) -> dict[str, Any]:
        from app.writers.api import create_series

        series = create_series(_rt(request), await request.json())
        return {"series": series.model_dump()}

    @app.get("/api/series/{slug}")
    async def get_series(request: Request, slug: str) -> dict[str, Any]:
        from app.writers.api import series_payload

        return series_payload(_rt(request), slug)

    @app.put("/api/series/{slug}")
    async def put_series(request: Request, slug: str) -> dict[str, Any]:
        from app.writers.api import series_payload, update_series

        update_series(_rt(request), slug, await request.json())
        return series_payload(_rt(request), slug)

    @app.delete("/api/series/{slug}")
    async def delete_series_api(request: Request, slug: str) -> dict[str, Any]:
        from app.writers.api import delete_series

        delete_series(_rt(request), slug)
        return {"ok": True}

    @app.post("/api/series/{slug}/generate")
    async def generate_series(request: Request, slug: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        if payload.get("resume"):
            return {"progress": _rt(request).series_runner.resume(slug)}
        numbers = [int(n) for n in payload.get("episodes") or []]
        progress = _rt(request).series_runner.start(
            slug,
            str(payload.get("stage") or "all"),
            numbers or None,
            regenerate=bool(payload.get("regenerate")),
        )
        return {"progress": progress}

    @app.get("/api/series/{slug}/references")
    async def series_references(request: Request, slug: str) -> dict[str, Any]:
        return _rt(request).writers.references.payload(slug)

    @app.post("/api/series/{slug}/references")
    async def add_series_reference(request: Request, slug: str) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        current.writers.references.add(slug, str(payload.get("source") or ""), str(payload.get("notes") or ""))
        return current.writers.references.payload(slug)

    @app.put("/api/series/{slug}/references/{item_id}")
    async def edit_series_reference(request: Request, slug: str, item_id: str) -> dict[str, Any]:
        current = _rt(request)
        payload = await request.json()
        current.writers.references.set_notes(slug, item_id, str(payload.get("notes") or ""))
        return current.writers.references.payload(slug)

    @app.delete("/api/series/{slug}/references/{item_id}")
    async def delete_series_reference(request: Request, slug: str, item_id: str) -> dict[str, Any]:
        current = _rt(request)
        current.writers.references.remove(slug, item_id)
        return current.writers.references.payload(slug)

    @app.put("/api/series/{slug}/episodes/{number}")
    async def put_series_episode(request: Request, slug: str, number: int) -> dict[str, Any]:
        from app.writers.api import save_episode, series_payload

        payload = await request.json()
        save_episode(_rt(request), slug, number, str(payload.get("script") or ""))
        return series_payload(_rt(request), slug)

    @app.put("/api/series/{slug}/pilot")
    async def put_series_pilot(request: Request, slug: str) -> dict[str, Any]:
        from app.writers.api import save_pilot, series_payload

        payload = await request.json()
        save_pilot(_rt(request), slug, str(payload.get("script") or ""))
        return series_payload(_rt(request), slug)

    @app.post("/api/series/{slug}/pilot/review")
    async def review_series_pilot(request: Request, slug: str) -> dict[str, Any]:
        from app.writers.api import review_pilot

        payload = await request.json()
        series = review_pilot(_rt(request), slug, bool(payload.get("approved")), str(payload.get("notes") or ""))
        return {"series": series.model_dump()}

    @app.post("/api/series/{slug}/export")
    async def export_series(request: Request, slug: str) -> dict[str, Any]:
        from app.writers.export import export_episode, export_pilot

        current = _rt(request)
        payload = await request.json()
        overwrite = bool(payload.get("overwrite"))
        if str(payload.get("target") or "") == "pilot":
            name = export_pilot(current.montage, current.series, slug, overwrite=overwrite)
        else:
            try:
                number = int(payload.get("number"))
            except (TypeError, ValueError) as exc:
                raise ValidationFailed("Избери номер на епизод.") from exc
            name = export_episode(current.montage, current.series, slug, number, overwrite=overwrite)
        return {"project": name}

    @app.get("/api/tts")
    async def tts_engines(request: Request) -> dict[str, Any]:
        current = _rt(request)
        return {"engines": current.tts.list_public(), "ffmpeg": current.ffmpeg.public_info()}

    @app.get("/api/montage")
    async def montage_caps(request: Request) -> dict[str, Any]:
        return _rt(request).montage.capabilities()

    @app.post("/api/script/split")
    async def split_script_api(request: Request) -> dict[str, Any]:
        payload = await request.json()
        scenes = _rt(request).montage.narration.split(str(payload.get("text") or payload.get("script") or ""))
        return {"scenes": scenes}

    @app.get("/api/projects")
    async def list_projects(request: Request) -> dict[str, Any]:
        return {"projects": _rt(request).montage.list_projects()}

    @app.post("/api/projects")
    async def save_project(request: Request) -> dict[str, Any]:
        payload = await request.json()
        project = _rt(request).montage.save_project(payload)
        return {"project": project.to_dict()}

    @app.get("/api/projects/{name}")
    async def get_project(request: Request, name: str) -> dict[str, Any]:
        current = _rt(request)
        project = current.montage.get_project(name)
        hero = current.montage.store.hero_summary(project.name)
        locked = bool(hero) and hero.get("id") == project.character_id
        missing = (
            bool(project.character_id) and not locked and not current.consistency.has_character(project.character_id)
        )
        return {
            "project": project.to_dict(),
            "hero": hero if locked else None,
            "missing_characters": [project.character_id] if missing else [],
        }

    @app.post("/api/projects/{name}/hero")
    async def project_hero(request: Request, name: str) -> dict[str, Any]:
        current = _rt(request)
        payload = await _json_or_empty(request)
        character_id = str(payload.get("character_id") or "").strip()
        if not character_id:
            raise ValidationFailed("Избери герой.")
        if not payload.get("confirm"):
            return current.montage.hero_preview(name, character_id)
        project = current.montage.lock_hero(name, character_id)
        return {"project": project.to_dict(), "hero": current.montage.store.hero_summary(project.name)}

    @app.delete("/api/projects/{name}/hero")
    async def project_hero_unlock(request: Request, name: str) -> dict[str, Any]:
        project = _rt(request).montage.unlock_hero(name)
        return {"project": project.to_dict(), "hero": None}

    @app.get("/api/projects/{name}/hero/images/{index}")
    async def project_hero_image(request: Request, name: str, index: int):
        store = _rt(request).montage.store
        entity = _rt(request).consistency.read_folder(store.hero_dir(name))
        if entity is None or not 0 <= index < len(entity.image_paths):
            raise HTTPException(status_code=404, detail="Hero image not found")
        path = Path(entity.image_paths[index])
        return FileResponse(path, media_type=sniff_image_mime(path.read_bytes()))

    @app.get("/api/projects/{name}/cast")
    async def project_cast(request: Request, name: str) -> dict[str, Any]:
        montage = _rt(request).montage
        project = montage.get_project(name)
        return {"cast": montage.store.cast_summary(name), "effective": montage.effective_cast(project)}

    @app.put("/api/projects/{name}/cast")
    async def project_cast_set(request: Request, name: str) -> dict[str, Any]:
        montage = _rt(request).montage
        payload = await _json_or_empty(request)
        ids = payload.get("cast")
        if not isinstance(ids, list):
            raise ValidationFailed("Подай списък с герои.")
        if not payload.get("confirm"):
            return montage.cast_preview(name, ids)
        project = montage.set_cast(name, ids)
        return {"project": project.to_dict(), "cast": montage.store.cast_summary(project.name)}

    @app.get("/api/projects/{name}/cast/{character_id}/images/{index}")
    async def project_cast_image(request: Request, name: str, character_id: str, index: int):
        current = _rt(request)
        try:
            folder = current.montage.store.cast_dir(name, character_id)
        except ValidationFailed:
            raise HTTPException(status_code=404, detail="Cast image not found")
        entity = current.consistency.read_folder(folder)
        if entity is None or not 0 <= index < len(entity.image_paths):
            raise HTTPException(status_code=404, detail="Cast image not found")
        path = Path(entity.image_paths[index])
        return FileResponse(path, media_type=sniff_image_mime(path.read_bytes()))

    @app.put("/api/projects/{name}")
    async def put_project(request: Request, name: str) -> dict[str, Any]:
        payload = await request.json()
        payload["name"] = name
        project = _rt(request).montage.save_project(payload)
        return {"project": project.to_dict()}

    @app.put("/api/projects/{name}/beats/{beat_id}/media")
    async def set_beat_media(request: Request, name: str, beat_id: str) -> dict[str, Any]:
        """Use a gallery image or clip (for example one the person uploaded) as this beat's shot."""
        current = _rt(request)
        payload = await request.json()
        asset_id = payload.get("asset_id") or None
        if asset_id:
            asset = current.gallery.get(str(asset_id))
            if asset.kind not in {"image", "video"}:
                raise ValidationFailed("За кадър става само снимка или видео.")
        store = current.montage.store
        project = store.load(name)
        beat = next((b for scene in project.scenes for b in scene.beats if b.id == beat_id), None)
        if beat is None:
            raise AtelierError("Няма такъв кадър.", code="not_found", status_code=404)
        old_asset_id = beat.asset_id
        beat.asset_id = asset_id
        beat.reuse_of = None
        follow_reuse([b for scene in project.scenes for b in scene.beats], beat.id, old_asset_id, asset_id)
        store.save(project)
        return {"project": store.load(name).to_dict()}

    @app.post("/api/projects/{name}/beats/{beat_id}/still")
    async def beat_cloud_still(request: Request, name: str, beat_id: str) -> dict[str, Any]:
        """Make one beat's still on a cloud model. Without `confirm` it returns the estimate and spends nothing."""
        current = _rt(request)
        payload = await request.json()
        return await current.montage.generate_beat_still(
            name,
            beat_id,
            provider=payload.get("provider"),
            model=payload.get("model"),
            candidates=parse_candidates(payload.get("candidates")),
            confirm=payload.get("confirm") is True,
        )

    @app.post("/api/join")
    async def join_clips(request: Request) -> dict[str, Any]:
        import asyncio

        current = _rt(request)
        payload = await request.json()
        asset = await asyncio.to_thread(
            current.joiner.join,
            list(payload.get("items") or []),
            aspect=str(payload.get("aspect") or "16:9"),
            keep_audio=payload.get("keep_audio", True) is not False,
            fade=float(payload.get("fade") or 0),
            image_seconds=float(payload.get("image_seconds") or 4),
            music_asset_id=payload.get("music_asset_id") or None,
            music_volume=float(payload.get("music_volume") or 0.25),
            title=str(payload.get("title") or ""),
        )
        return {"asset": asset.to_public_dict()}

    @app.delete("/api/projects/{name}")
    async def delete_project(request: Request, name: str) -> dict[str, Any]:
        _rt(request).montage.delete_project(name)
        return {"ok": True}

    @app.post("/api/projects/{name}/split")
    async def split_project(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        script = str(payload.get("script") or "")
        if not script:
            project = _rt(request).montage.get_project(name)
            script = project.script
        project = _rt(request).montage.split_into_project(name, script)
        return {"project": project.to_dict()}

    @app.post("/api/projects/{name}/narrate")
    async def narrate_project(request: Request, name: str) -> dict[str, Any]:
        job = _rt(request).montage.enqueue(name, kind="narrate")
        return {"job": job.to_public_dict()}

    @app.post("/api/projects/{name}/render")
    async def render_project(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        job = _rt(request).montage.enqueue(
            name,
            kind="render",
            extra={"preview": bool(payload.get("preview")), "shorts": bool(payload.get("shorts"))},
        )
        return {"job": job.to_public_dict()}

    @app.post("/api/projects/{name}/autofill/estimate")
    async def autofill_estimate(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        return await _rt(request).montage.estimate_autofill(name, animate=bool(payload.get("animate")))

    @app.post("/api/projects/{name}/autofill")
    async def autofill_project(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        return await _rt(request).montage.autofill(
            name,
            confirm=bool(payload.get("confirm")),
            animate=bool(payload.get("animate")),
        )

    @app.post("/api/projects/{name}/polish")
    async def polish_project(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        suggestions = await _rt(request).montage.polish_suggest(name, model=payload.get("model"))
        return {"suggestions": suggestions, "applied": False}

    @app.post("/api/projects/{name}/polish/apply")
    async def apply_polish(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        project = _rt(request).montage.apply_polish(name, payload.get("suggestions"))
        return {"project": project.to_dict(), "applied": True}

    @app.post("/api/montage/{name}/storyboard")
    @app.post("/api/projects/{name}/storyboard")
    async def storyboard_project(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        return await _rt(request).montage.storyboard(
            name,
            model=payload.get("model"),
            regenerate=bool(payload.get("regenerate", True)),
        )

    @app.get("/api/montage/{name}/storyboard.csv")
    @app.get("/api/projects/{name}/storyboard.csv")
    async def storyboard_csv(request: Request, name: str) -> Response:
        body = _rt(request).montage.storyboard_csv(name)
        return Response(content=body, media_type="text/csv")

    @app.post("/api/montage/{name}/hook")
    @app.post("/api/projects/{name}/hook")
    async def hook_project(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        return await _rt(request).montage.hook_propose(
            name,
            title=str(payload.get("title") or name),
            thumbnail=str(payload.get("thumbnail") or ""),
            model=payload.get("model"),
        )

    @app.post("/api/montage/{name}/hook/apply")
    @app.post("/api/projects/{name}/hook/apply")
    async def hook_apply_project(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        project = _rt(request).montage.hook_apply(name, int(payload.get("index") or 0))
        return {"project": project.to_dict(), "applied": True}

    @app.post("/api/montage/{name}/review")
    @app.post("/api/projects/{name}/review")
    async def review_project(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        return await _rt(request).montage.review(
            name,
            model=payload.get("model"),
            confirm=bool(payload.get("confirm")),
            lint_only=bool(payload.get("lint_only")),
        )

    @app.post("/api/montage/{name}/frames/estimate")
    @app.post("/api/projects/{name}/frames/estimate")
    async def frames_estimate(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        return await _rt(request).montage.estimate_beat_frames(
            name, animate=bool(payload.get("animate")), candidates=parse_candidates(payload.get("candidates"))
        )

    @app.post("/api/montage/{name}/frames")
    @app.post("/api/projects/{name}/frames")
    async def frames_generate(request: Request, name: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        return await _rt(request).montage.generate_beat_frames(
            name,
            confirm=bool(payload.get("confirm")),
            animate=bool(payload.get("animate")),
            candidates=parse_candidates(payload.get("candidates")),
        )

    @app.get("/api/montage/{name}/packaging")
    @app.get("/api/projects/{name}/packaging")
    async def packaging_project(request: Request, name: str) -> dict[str, Any]:
        return _rt(request).montage.packaging(name)

    # ---- music video (MeloForge calls these from its backend) ----
    @app.get("/api/musicvideo")
    async def musicvideo_list(request: Request) -> dict[str, Any]:
        return {"clips": _rt(request).musicvideo.list()}

    @app.get("/api/musicvideo/video-models")
    async def musicvideo_video_models(request: Request) -> dict[str, Any]:
        return {"models": await _rt(request).musicvideo.video_models()}

    @app.post("/api/musicvideo")
    async def musicvideo_create(request: Request) -> dict[str, Any]:
        return await _rt(request).musicvideo.create(await _json_or_empty(request))

    @app.delete("/api/musicvideo/{name}")
    async def musicvideo_delete(request: Request, name: str) -> dict[str, Any]:
        return _rt(request).musicvideo.delete(name)

    @app.get("/api/musicvideo/{name}")
    async def musicvideo_get(request: Request, name: str) -> dict[str, Any]:
        service = _rt(request).musicvideo
        return service.public(service.load(name))

    @app.post("/api/musicvideo/{name}/confirm")
    async def musicvideo_confirm(request: Request, name: str) -> dict[str, Any]:
        result = await _rt(request).musicvideo.confirm(name)
        return {**result, "job_id": name}

    @app.get("/api/lipsync/models")
    async def lipsync_models(request: Request, refresh: bool = False) -> dict[str, Any]:
        import asyncio

        from app.musicvideo.lipsync import catalog, gpu_memory_gb, refresh_prices

        current = _rt(request)
        if refresh:
            await asyncio.to_thread(refresh_prices, current.paths)
        gpu = await asyncio.to_thread(gpu_memory_gb)
        return {"gpu_gb": gpu, "models": catalog(current.paths, gpu_gb=gpu, has_fal_key=bool(current.secrets.get("fal")),
                                                          has_modal_lipsync_key=bool(current.secrets.get("modal-lipsync")))}

    # ---- publish folders (Видеа\Atelier\...) ----
    def _publish_info(folder: Path) -> dict[str, Any]:
        manifest = folder / "publish.json"
        data = None
        if manifest.is_file():
            import json as _json

            data = _json.loads(manifest.read_text(encoding="utf-8"))
        return {"folder": str(folder), "exists": folder.is_dir(), "manifest": data}

    # Declared before /api/publish/{name}: "jobs" and "open" are not project names.
    @app.post("/api/publish/jobs")
    async def publish_job_start(request: Request) -> dict[str, Any]:
        """Publish in the background: {"project": name} for a clip, or a finished video file
        {"videos": {"16x9": path, "9x16": path}, "song_dir": path, "source": "visualizer"|"loop", ...}."""
        payload = await _json_or_empty(request)
        videos = payload.get("videos") or {}
        if not isinstance(videos, dict):
            raise HTTPException(status_code=422, detail="videos must be an object")
        return _rt(request).publisher.start_job(
            project=str(payload["project"]) if payload.get("project") else None,
            videos={str(k): str(v) for k, v in videos.items()}, song_dir=str(payload.get("song_dir") or ""),
            source=str(payload.get("source") or ""), lyrics_on_screen=bool(payload.get("lyrics_on_screen")),
            video_model=str(payload.get("video_model") or ""), social=payload.get("social", True) is not False)

    @app.get("/api/publish/jobs/{job_id}")
    async def publish_job(request: Request, job_id: str) -> dict[str, Any]:
        job = _rt(request).publisher.job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Unknown publish job (Atelier was restarted?).")
        return job

    @app.post("/api/publish/open")
    async def publish_open_folder(request: Request) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        folder = _rt(request).publisher.open_inside(str(payload.get("folder") or ""))
        return {"ok": True, "folder": str(folder)}

    @app.get("/api/publish/{name}")
    async def publish_info(request: Request, name: str) -> dict[str, Any]:
        return _publish_info(_rt(request).publisher.folder_for(name))

    @app.post("/api/publish/{name}")
    async def publish_project(request: Request, name: str) -> dict[str, Any]:
        import asyncio

        payload = await _json_or_empty(request)
        return await asyncio.to_thread(_rt(request).publisher.publish, name, vertical=payload.get("vertical", True) is not False)

    @app.post("/api/publish/{name}/open")
    async def publish_open(request: Request, name: str) -> dict[str, Any]:
        current = _rt(request)
        folder = current.publisher.folder_for(name)
        current.publisher.open(folder)
        return {"ok": True, "folder": str(folder)}

    @app.post("/api/musicvideo/{name}/publish")
    async def musicvideo_publish(request: Request, name: str) -> dict[str, Any]:
        import asyncio

        return await asyncio.to_thread(_rt(request).publisher.publish_clip, name)

    @app.post("/api/musicvideo/{name}/open")
    async def musicvideo_open(request: Request, name: str) -> dict[str, Any]:
        current = _rt(request)
        folder = current.publisher.clip_folder(current.musicvideo.load(name))
        current.publisher.open(folder)
        return {"ok": True, "folder": str(folder)}

    @app.get("/api/overview")
    async def studio_overview(request: Request) -> dict[str, Any]:
        import asyncio

        from app.overview import overview

        return await asyncio.to_thread(overview, _rt(request))

    @app.post("/api/musicvideo/{name}/shots/{shot_id}/redo")
    async def musicvideo_redo(request: Request, name: str, shot_id: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        prompt = payload.get("prompt")
        return await _rt(request).musicvideo.redo_shot(name, shot_id, note=str(payload.get("note") or ""),
                                                       confirm=bool(payload.get("confirm")),
                                                       prompt=str(prompt) if prompt is not None else None)

    @app.post("/api/musicvideo/{name}/shots/{shot_id}/pick")
    async def musicvideo_pick(request: Request, name: str, shot_id: str) -> dict[str, Any]:
        payload = await _json_or_empty(request)
        return await _rt(request).musicvideo.pick_picture(name, shot_id, str(payload.get("asset_id") or ""))

    @app.post("/api/musicvideo/{name}/lyric-shift")
    async def musicvideo_lyric_shift(request: Request, name: str) -> dict[str, Any]:
        """Free text timing fix: {"all": s, "lines": {"<section>:<n>": s}, "rerender": true}."""
        payload = await _json_or_empty(request)
        lines = payload.get("lines") or {}
        if not isinstance(lines, dict):
            raise HTTPException(status_code=422, detail="lines must be an object")
        try:
            return await _rt(request).musicvideo.set_lyric_shift(
                name, all_seconds=float(payload.get("all") or 0), lines={str(k): float(v) for k, v in lines.items()},
                rerender=payload.get("rerender", True) is not False)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Времената трябва да са числа в секунди.") from exc

    @app.post("/api/musicvideo/{name}/audio")
    async def musicvideo_audio_replace(request: Request, name: str) -> dict[str, Any]:
        """Free fix: the same song with another voice (a MeloForge voice swap) goes into the finished clip."""
        payload = await _json_or_empty(request)
        if not str(payload.get("song_dir") or "").strip():
            raise HTTPException(status_code=422, detail="song_dir is required (the folder MeloForge exported).")
        return await _rt(request).musicvideo.replace_audio(name, str(payload["song_dir"]))

    @app.post("/api/musicvideo/{name}/rerender")
    async def musicvideo_rerender(request: Request, name: str) -> dict[str, Any]:
        return await _rt(request).musicvideo.rerender(name)

    @app.get("/api/musicvideo/{name}/audio")
    async def musicvideo_audio(request: Request, name: str) -> FileResponse:
        data = _rt(request).musicvideo.load(name)
        path = Path(str((data.get("song") or {}).get("audio") or ""))
        if not path.is_file():
            raise HTTPException(status_code=404, detail="The song file is missing.")
        media = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac"}.get(path.suffix.lower(), "audio/mpeg")
        return FileResponse(path, media_type=media)

    @app.get("/api/musicvideo/{name}/video")
    async def musicvideo_video(request: Request, name: str) -> FileResponse:
        data = _rt(request).musicvideo.load(name)
        path = Path(str((data.get("outputs") or {}).get("video") or ""))
        if not path.is_file():
            raise HTTPException(status_code=404, detail="The clip is not rendered yet.")
        return FileResponse(path, media_type="video/mp4", filename=path.name)

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def _rt(request: Request) -> Runtime:
        current = getattr(request.app.state, "rt", None) or rt
        if current is None:
            raise HTTPException(status_code=503, detail="Runtime not ready")
        return current

    async def _json_or_empty(request: Request) -> dict[str, Any]:
        try:
            payload = await request.json()
        except Exception:
            return {}
        return payload if isinstance(payload, dict) else {}

    return app


app = create_app()
