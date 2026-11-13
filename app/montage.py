from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Callable

from app.db import Database, dump_params, utcnow
from app.errors import ValidationFailed
from app.ffmpeg_util import Ffmpeg, GRADE_PRESETS
from app.gallery import Gallery
from app.image_service import ImageService
from app.narration import NarrationService
from app.paths import Paths
from app.polish import PolishHelper
from app.projects import MontageProject, ProjectStore, SceneState, slugify
from app.render import Renderer
from app.schemas import CostEstimate, JobRecord
from app.scriptsplit import split_script
from app.service import JobService
from app.tts.defaults import tts_defaults_public
from app.tts.registry import TTSRegistry


class MontageService:
    def __init__(
        self,
        paths: Paths,
        db: Database,
        gallery: Gallery,
        tts: TTSRegistry,
        ffmpeg: Ffmpeg,
        jobs: JobService,
        images: ImageService,
        polish: PolishHelper,
    ) -> None:
        self.paths = paths
        self.db = db
        self.gallery = gallery
        self.tts = tts
        self.ffmpeg = ffmpeg
        self.jobs = jobs
        self.images = images
        self.polish = polish
        self.store = ProjectStore(paths)
        self.narration = NarrationService(paths, tts)
        self.renderer = Renderer(paths, ffmpeg, gallery)

    def capabilities(self) -> dict[str, Any]:
        return {
            "ffmpeg": self.ffmpeg.public_info(),
            "tts": self.tts.list_public(),
            "tts_defaults": tts_defaults_public(),
            "grades": list(GRADE_PRESETS),
            "aspects": ["16:9", "9:16"],
            "target": {
                "youtube": {"aspect": "16:9", "resolution": "1080p", "minutes": "10-12"},
                "shorts": {"aspect": "9:16", "resolution": "1080x1920"},
            },
        }

    def list_projects(self) -> list[dict[str, Any]]:
        return self.store.list()

    def get_project(self, name: str) -> MontageProject:
        return self.store.load(name)

    def save_project(self, payload: dict[str, Any]) -> MontageProject:
        return self.store.upsert(payload)

    def split_into_project(self, name: str, script: str) -> MontageProject:
        slug = slugify(name)
        scenes = [SceneState.from_script(s) for s in split_script(script)]
        if not scenes:
            raise ValidationFailed(
                "No scenes found. A # title is not a scene — use ## headings, Scene: labels, "
                "or paragraphs. The grey placeholder text is not the script; type or keep the sample."
            )
        payload = {"name": slug, "script": script, "scenes": [s.to_dict() for s in scenes]}
        if self.store.path_for(slug).is_file():
            current = self.store.load(slug).to_dict()
            current.update(payload)
            return self.store.save(MontageProject.from_dict(current))
        return self.store.upsert(payload)

    def narrate(self, name: str, *, progress=None) -> dict[str, Any]:
        project = self.store.load(name)
        result = self.narration.narrate_project(project, progress=progress)
        self.store.save(project)
        return {**result, "project": project.to_dict()}

    async def polish_suggest(self, name: str, *, model: str | None = None) -> dict[str, Any]:
        project = self.store.load(name)
        chosen = (model or project.polish_model or "").strip()
        suggestions = await self.polish.suggest(project.script or "\n\n".join(s.text for s in project.scenes), model=chosen)
        extra = dict(project.extra or {})
        extra["polish"] = suggestions
        project.extra = extra
        project.polish_model = chosen
        self.store.save(project)
        return suggestions

    def apply_polish(self, name: str, suggestions: dict[str, Any] | None = None) -> MontageProject:
        project = self.store.load(name)
        data = suggestions or (project.extra or {}).get("polish") or {}
        scenes_in = data.get("scenes") or []
        if not scenes_in:
            raise ValidationFailed("No polish suggestions to apply. Click AI polish first.")
        project.scenes = [SceneState.from_dict(item) for item in scenes_in]
        if data.get("title"):
            extra = dict(project.extra or {})
            extra["youtube_title"] = data["title"]
            extra["youtube_description"] = data.get("description") or ""
            project.extra = extra
        return self.store.save(project)

    async def estimate_autofill(self, name: str, *, animate: bool = False) -> dict[str, Any]:
        project = self.store.load(name)
        empty = [scene for scene in project.scenes if not scene.asset_ids]
        components: list[dict[str, Any]] = []
        total = 0.0
        known = True
        if not empty:
            return {
                "needed": 0,
                "animate": animate,
                "estimate": CostEstimate(known=True, amount_usd=0.0, reason="All scenes already have assets.").to_dict(),
                "scenes": [],
                "confirm_required": True,
                "note": "Auto-fill never runs until you confirm. Nothing will be spent yet.",
            }
        if not project.image_model:
            raise ValidationFailed("Pick an image model on the project before auto-fill.")
        for scene in empty:
            payload = {
                "provider": project.image_provider,
                "model": project.image_model,
                "prompt": scene.shot_prompt or scene.text,
                "n": 1,
                "aspect_ratio": project.aspect or "16:9",
                "character_id": project.character_id,
                "style_id": project.style_id,
            }
            _req, _model, cost = await self.images.prepare(payload)
            amount = cost.amount_usd if cost.known and cost.amount_usd is not None else None
            if amount is None:
                known = False
            else:
                total += amount
            item: dict[str, Any] = {
                "scene_id": scene.id,
                "kind": "image",
                "prompt": payload["prompt"],
                "estimate": cost.to_dict(),
            }
            if animate:
                if not project.video_model:
                    raise ValidationFailed("Pick a video model on the project to animate auto-filled stills.")
                duration = int(max(4, min(8, round(scene.duration or 5))))
                video_payload = {
                    "provider": project.video_provider,
                    "model": project.video_model,
                    "prompt": scene.shot_prompt or scene.text,
                    "duration": duration,
                    "aspect_ratio": project.aspect or "16:9",
                    "character_id": project.character_id,
                    "style_id": project.style_id,
                }
                _vreq, _vmodel, vcost = await self.jobs.prepare_request(video_payload)
                item["animate"] = {"duration": duration, "estimate": vcost.to_dict()}
                if vcost.known and vcost.amount_usd is not None:
                    total += vcost.amount_usd
                else:
                    known = False
            components.append(item)
        estimate = CostEstimate(
            known=known,
            amount_usd=round(total, 4) if known else None,
            reason=None if known else "One or more models have unknown SKUs.",
            components=components,
        )
        return {
            "needed": len(empty),
            "animate": animate,
            "estimate": estimate.to_dict(),
            "scenes": components,
            "confirm_required": True,
            "note": "Auto-fill never runs until you confirm. Review the estimate, then click confirm.",
        }

    async def autofill(self, name: str, *, confirm: bool = False, animate: bool = False) -> dict[str, Any]:
        preview = await self.estimate_autofill(name, animate=animate)
        if not confirm:
            raise ValidationFailed(
                "Auto-fill can spend money. Review the estimate and call again with confirm=true "
                "(or click Confirm auto-fill in the UI).",
                supported={"estimate": preview},
            )
        project = self.store.load(name)
        filled = []
        spent = 0.0
        for scene in project.scenes:
            if scene.asset_ids:
                continue
            image = await self.images.generate(
                {
                    "provider": project.image_provider,
                    "model": project.image_model,
                    "prompt": scene.shot_prompt or scene.text,
                    "n": 1,
                    "aspect_ratio": project.aspect or "16:9",
                    "character_id": project.character_id,
                    "style_id": project.style_id,
                }
            )
            assets = image.get("assets") or []
            if assets:
                scene.asset_ids = [assets[0]["id"]]
            cost = image.get("actual_cost") or 0
            spent += float(cost or 0)
            if animate and project.video_model and assets:
                duration = int(max(4, min(8, round(scene.duration or 5))))
                job = await self.jobs.submit(
                    {
                        "provider": project.video_provider,
                        "model": project.video_model,
                        "prompt": scene.shot_prompt or scene.text,
                        "duration": duration,
                        "aspect_ratio": project.aspect or "16:9",
                        "character_id": project.character_id,
                        "style_id": project.style_id,
                        "first_frame_asset_id": assets[0]["id"],
                    }
                )
                extra = dict(project.extra or {})
                animate_jobs = dict(extra.get("animate_jobs") or {})
                animate_jobs[scene.id] = job.id
                extra["animate_jobs"] = animate_jobs
                project.extra = extra
            filled.append({"scene_id": scene.id, "asset_ids": scene.asset_ids})
        self.store.save(project)
        return {"project": project.to_dict(), "filled": filled, "spent_usd": spent, "estimate": preview["estimate"]}

    def render(
        self,
        name: str,
        *,
        preview: bool = False,
        shorts: bool = False,
        progress=None,
    ) -> dict[str, Any]:
        project = self.store.load(name)
        dest, plan = self.renderer.render(project, preview=preview, shorts=shorts, progress=progress)
        project.last_render_path = str(dest)
        extra = dict(project.extra or {})
        extra["last_render_plan"] = {
            "preview": plan.preview,
            "aspect": plan.aspect,
            "width": plan.width,
            "height": plan.height,
            "grade": plan.grade,
            "grain": plan.grain,
            "duck": plan.duck,
            "lufs": plan.lufs,
            "burn_subs": plan.burn_subs,
            "filters": plan.joined_filters(),
            "notes": plan.notes,
        }
        project.extra = extra
        self.store.save(project)
        return {"path": str(dest), "plan": plan.to_dict(), "project": project.to_dict()}

    def enqueue(self, name: str, *, kind: str, extra: dict[str, Any] | None = None) -> JobRecord:
        project = self.store.load(name)
        job_id = uuid.uuid4().hex[:12]
        payload = {"project": project.name, **(extra or {})}
        if kind == "render":
            model = "ffmpeg"
        elif kind == "narrate":
            model = str(payload.get("engine") or project.engine or "kokoro")
        else:
            model = str(payload.get("engine") or project.engine or "ffmpeg")
        job = JobRecord(
            id=job_id,
            provider="local",
            model=model,
            prompt=f"{kind}:{project.name}",
            status="queued",
            params_json=dump_params(payload),
            extra_json=json.dumps({"progress": 0, "stage": "queued", "project": project.name}),
            kind=kind,
        )
        return self.db.insert_job(job)

    def process_job(self, job: JobRecord, progress: Callable | None = None) -> JobRecord:
        params = json.loads(job.params_json or "{}")
        name = params.get("project")
        if not name:
            raise ValidationFailed("Render/narrate job is missing a project name.")

        def report(pct: int, stage: str) -> None:
            extra = json.loads((self.db.get_job(job.id) or job).extra_json or "{}")
            extra["progress"] = pct
            extra["stage"] = stage
            self.db.update_job(job.id, extra_json=json.dumps(extra))
            if progress:
                progress(pct, stage)

        try:
            if job.kind == "narrate":
                result = self.narrate(name, progress=report)
                output = result.get("narration_path")
            elif job.kind == "render":
                result = self.render(
                    name,
                    preview=bool(params.get("preview")),
                    shorts=bool(params.get("shorts")),
                    progress=report,
                )
                output = result.get("path")
            else:
                raise ValidationFailed(f"Unknown local job kind '{job.kind}'.")
            extra = json.loads((self.db.get_job(job.id) or job).extra_json or "{}")
            extra["result"] = {k: v for k, v in result.items() if k != "project"}
            extra["progress"] = 100
            extra["stage"] = "completed"
            fields = {
                "status": "completed",
                "output_path": output,
                "completed_at": utcnow(),
                "extra_json": json.dumps(extra),
            }
            updated = self.db.update_job(job.id, **fields)
            assert updated
            if output and self.gallery:
                kind = "audio" if job.kind == "narrate" else "video"
                try:
                    self.gallery.ingest_path(
                        Path(output),
                        kind=kind,
                        mime="audio/wav" if kind == "audio" else "video/mp4",
                        title=f"{job.kind} {name}",
                        prompt=job.prompt,
                        model=job.model,
                        provider="local",
                        tags=["montage", job.kind],
                        source="montage",
                        job_id=job.id,
                    )
                except Exception:
                    pass
            return updated
        except Exception as exc:
            extra = json.loads((self.db.get_job(job.id) or job).extra_json or "{}")
            extra["stage"] = "failed"
            updated = self.db.update_job(
                job.id,
                status="failed",
                error_message=str(exc),
                completed_at=utcnow(),
                extra_json=json.dumps(extra),
            )
            assert updated
            return updated
