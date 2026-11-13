from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.errors import AtelierError
from app.folder import open_folder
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
    skip_disk_providers: bool = False,
    include_openrouter: bool = True,
) -> FastAPI:
    rt = runtime

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal rt
        if rt is None:
            rt = build_runtime(
                extra_providers=extra_providers,
                skip_disk_providers=skip_disk_providers,
                include_openrouter=include_openrouter,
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
            "output_dir": str(current.settings.output_dir()),
        }

    @app.get("/api/providers")
    async def providers(request: Request) -> dict[str, Any]:
        current = _rt(request)
        return {"providers": current.registry.list_public()}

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
            "default_provider",
            "default_model",
            "per_job_spend_cap_usd",
            "daily_spend_cap_usd",
            "poll_interval_seconds",
            "poll_max_interval_seconds",
            "job_timeout_seconds",
            "block_unknown_cost_when_capped",
        }
        patch = {k: payload[k] for k in allowed if k in payload}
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

    return app


app = create_app()
