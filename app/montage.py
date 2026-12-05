from __future__ import annotations

import json
import random
import re
import uuid
from pathlib import Path
from typing import Any, Callable

from app.beat_cast import beat_cast, camera_anchor, camera_first_order, hero_name_set, legacy_cast
from app.beats import flatten_beats
from app.db import Database, dump_params, utcnow
from app.errors import AtelierError, ProviderError, ValidationFailed
from app.ffmpeg_util import Ffmpeg, GRADE_PRESETS
from app.gallery import Gallery
from app.hook import apply_hook, propose_hooks
from app.image_service import ImageService
from app.llm import DEFAULT_STORYBOARD_MODEL, DEFAULT_VISION_MODEL, JsonLLM
from app.narration import NarrationService
from app.packaging import packaging_check
from app.paths import Paths
from app.polish import PolishHelper
from app.projects import MontageProject, ProjectStore, SceneState, slugify
from app.render import Renderer
from app.review import contact_sheet, review_project
from app.schemas import CostEstimate, JobRecord
from app.scriptsplit import split_script
from app.service import JobService
from app.storyboard import (
    NEGATIVE_STILL,
    apply_reuse_assets,
    beats_to_csv,
    beats_to_markdown,
    build_storyboard,
    follow_reuse,
    unique_image_beats,
)
from app.tts.defaults import tts_defaults_public
from app.tts.registry import TTSRegistry


def _set_refs_trimmed(beat, trimmed: bool) -> None:
    """The flag describes the latest stills: set it when this run trimmed references, clear a stale one otherwise."""
    if trimmed and "refs_trimmed" not in beat.flags:
        beat.flags.append("refs_trimmed")
    elif not trimmed and "refs_trimmed" in beat.flags:
        beat.flags = [flag for flag in beat.flags if flag != "refs_trimmed"]


def parse_candidates(value: Any) -> int | None:
    """The candidates count from a request: None when absent, an int otherwise; anything non-numeric is a 4xx."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValidationFailed("Броят кандидати трябва да е число от 1 до 3.")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationFailed("Броят кандидати трябва да е число от 1 до 3.") from exc


def candidates_for(beat, requested: int | None) -> int:
    """How many candidate stills a beat gets: the request clamped to 1-3, else 2 for cast beats, 1 otherwise."""
    if requested is None:
        return 2 if beat.cast else 1
    return max(1, min(3, int(requested)))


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
        llm: JsonLLM | None = None,
    ) -> None:
        self.paths = paths
        self.db = db
        self.gallery = gallery
        self.tts = tts
        self.ffmpeg = ffmpeg
        self.jobs = jobs
        self.images = images
        self.polish = polish
        self.llm = llm or JsonLLM(polish.secrets)
        self.store = ProjectStore(paths)
        self.narration = NarrationService(paths, tts)
        self.renderer = Renderer(paths, ffmpeg, gallery)
        self.on_final_render: Callable | None = None  # copies a finished episode to its publish folder

    def _character_id(self, project: MontageProject) -> str | None:
        """The project's character, or None when it was deleted (GET /api/projects reports it as missing)."""
        character_id = project.character_id
        if not character_id:
            return None
        locked = self.store.hero_summary(project.name)
        if locked and locked.get("id") == character_id:
            return character_id
        return character_id if self.images.consistency.has_character(character_id) else None

    def _hero_for_beat(self, project: MontageProject, beat) -> str | None:
        """The locked hero, only for beats that show them, so other people do not get the hero's face."""
        hero = self._character_id(project)
        if not hero:
            return None
        try:
            full = self.images.consistency.get_character(hero).name or ""
        except Exception:
            full = ""
        return hero if legacy_cast(beat, hero, hero_name_set(hero, full)) else None

    def _video_character_id(self, project: MontageProject, beat) -> str | None:
        """i2v takes one character: the first visible cast member of the beat."""
        cast = beat_cast(project, beat, self.images.consistency)
        return cast[0]["id"] if cast else None

    def capabilities(self) -> dict[str, Any]:
        return {
            "ffmpeg": self.ffmpeg.public_info(),
            "tts": self.tts.list_public(),
            "tts_defaults": tts_defaults_public(),
            "grades": list(GRADE_PRESETS),
            "aspects": ["16:9", "9:16"],
            "storyboard": {
                "default_model": DEFAULT_STORYBOARD_MODEL,
                "vision_model": DEFAULT_VISION_MODEL,
                "negative_prompt": NEGATIVE_STILL,
            },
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
        payload = {k: v for k, v in payload.items() if k != "cast"}  # the cast changes only through set_cast
        is_new = not self.store.path_for(str(payload.get("name") or "")).is_file()
        if is_new:
            # A new project starts from the app's current defaults (local ComfyUI unless changed).
            settings = self.images.settings.current
            if not payload.get("image_provider") and settings.default_image_provider:
                payload["image_provider"] = settings.default_image_provider
                if not payload.get("image_model"):
                    payload["image_model"] = settings.default_image_model
        return self.store.upsert(payload)

    def hero_preview(self, name: str, character_id: str) -> dict[str, Any]:
        self.store.load(name)
        hero = self.images.consistency.get_character(character_id)
        style_id = hero.profile.get("style_id")
        warnings = []
        if not hero.image_paths:
            warnings.append("Ð“ÐµÑ€Ð¾ÑÑ‚ Ð½ÑÐ¼Ð° Ð¿Ð¾Ñ€Ñ‚Ñ€ÐµÑ‚Ð¸. Ð‘ÐµÐ· Ñ‚ÑÑ… Ð²ÑÑÐºÐ° ÑÑ†ÐµÐ½Ð° Ñ‰Ðµ Ð³Ð¾ Ñ€Ð¸ÑÑƒÐ²Ð° Ð¼Ð°Ð»ÐºÐ¾ Ñ€Ð°Ð·Ð»Ð¸Ñ‡Ð½Ð¾.")
        return {
            "confirm_required": True,
            "hero": {**hero.to_public_dict(), "style_id": style_id},
            "warnings": warnings,
        }

    def lock_hero(self, name: str, character_id: str) -> MontageProject:
        project = self.store.load(name)
        hero = self.images.consistency.get_character(character_id)
        self.store.lock_hero(project.name, self.paths.characters_dir / hero.id)
        project.character_id = hero.id
        if hero.profile.get("style_id"):
            project.style_id = hero.profile["style_id"]
        return self.store.save(project)

    def effective_cast(self, project: MontageProject) -> list[str]:
        """The project's cast, or just its hero when no cast was set (older projects)."""
        if project.cast:
            return list(project.cast)
        hero = self._character_id(project)
        return [hero] if hero else []

    def _cast_ids(self, ids: list[str]) -> list[str]:
        unique = list(dict.fromkeys(str(item).strip() for item in ids if str(item).strip()))
        for character_id in unique:
            if not self.images.consistency.has_character(character_id):
                raise ValidationFailed(f"Няма такъв герой: {character_id}")
        return unique

    def cast_preview(self, name: str, ids: list[str]) -> dict[str, Any]:
        self.store.load(name)
        members = []
        warnings = []
        for character_id in self._cast_ids(ids):
            character = self.images.consistency.get_character(character_id)
            members.append(character.to_public_dict())
            if not character.image_paths:
                warnings.append(f"{character.name} няма портрети.")
        return {"confirm_required": True, "cast": members, "warnings": warnings}

    def set_cast(self, name: str, ids: list[str]) -> MontageProject:
        """Freeze each new member into the project, unfreeze the removed ones. The hero is not changed."""
        project = self.store.load(name)
        wanted = self._cast_ids(ids)
        for character_id in project.cast:
            if character_id not in wanted:
                self.store.unlock_cast_member(project.name, character_id)
        for character_id in wanted:
            if not (self.store.cast_dir(project.name, character_id) / "meta.yaml").is_file():
                source = self.paths.characters_dir / character_id
                hero_copy = self.store.hero_dir(project.name)
                if character_id == project.character_id and (hero_copy / "meta.yaml").is_file():
                    source = hero_copy  # the hero is already frozen: the series keeps that version, not today's catalog
                self.store.lock_cast_member(project.name, character_id, source)
        project.cast = wanted
        return self.store.save(project)

    def unlock_hero(self, name: str) -> MontageProject:
        project = self.store.load(name)
        self.store.unlock_hero(project.name)
        project.character_id = None
        return self.store.save(project)

    def split_into_project(self, name: str, script: str) -> MontageProject:
        slug = slugify(name)
        scenes = [SceneState.from_script(s) for s in split_script(script)]
        if not scenes:
            raise ValidationFailed(
                "No scenes found. A # title is not a scene â€” use ## headings, Scene: labels, "
                "or paragraphs. The grey placeholder text is not the script; type or keep the sample."
            )
        hook = []
        current_extra = {}
        if self.store.path_for(slug).is_file():
            current = self.store.load(slug)
            hook = [s.to_dict() for s in current.scenes if s.id == "s00-hook"]
            current_extra = dict(current.extra or {})
        payload = {
            "name": slug,
            "script": script,
            "scenes": hook + [s.to_dict() for s in scenes],
            "extra": current_extra,
        }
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
                "project": project.name,
                "character_id": self._character_id(project),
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
                    "project": project.name,
                    "character_id": self._character_id(project),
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
                    "project": project.name,
                    "character_id": self._character_id(project),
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
                        "project": project.name,
                        "character_id": self._character_id(project),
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

    async def storyboard(self, name: str, *, model: str | None = None, regenerate: bool = False) -> dict[str, Any]:
        project = self.store.load(name)
        project, meta = await build_storyboard(
            project, self.llm, model=model, regenerate=regenerate, consistency=self.images.consistency
        )
        self.store.save(project)
        beats = flatten_beats(project.scenes)
        return {
            "project": project.to_dict(),
            "meta": meta,
            "beats": [b.to_dict() for b in beats],
            "markdown": beats_to_markdown(beats),
        }

    def storyboard_csv(self, name: str) -> str:
        project = self.store.load(name)
        return beats_to_csv(flatten_beats(project.scenes))

    async def hook_propose(self, name: str, *, title: str, thumbnail: str, model: str | None = None) -> dict[str, Any]:
        project = self.store.load(name)
        result = await propose_hooks(project, self.llm, title=title, thumbnail=thumbnail, model=model)
        self.store.save(project)
        return {**result, "project": project.to_dict()}

    def hook_apply(self, name: str, index: int = 0) -> MontageProject:
        project = self.store.load(name)
        try:
            project = apply_hook(project, index)
        except ValueError as exc:
            raise ValidationFailed(str(exc)) from exc
        return self.store.save(project)

    async def estimate_beat_frames(
        self, name: str, *, animate: bool = False, candidates: int | None = None
    ) -> dict[str, Any]:
        project = self.store.load(name)
        beats = unique_image_beats(flatten_beats(project.scenes))
        needed = [b for b in beats if not b.asset_id]
        if not needed:
            return {
                "needed": 0,
                "estimate": CostEstimate(known=True, amount_usd=0.0, reason="All unique beats already have stills.").to_dict(),
                "beats": [],
                "confirm_required": True,
                "note": "Stills are not generated until you confirm.",
            }
        if not project.image_model:
            raise ValidationFailed("Pick an image model before generating beat stills.")
        components = []
        total = 0.0
        known = True
        for beat in needed:
            payload = self._beat_image_payload(project, beat)
            _req, _model, cost = await self.images.prepare(payload)
            count = candidates_for(beat, candidates)
            amount = cost.amount_usd if cost.known and cost.amount_usd is not None else None
            cost_dict = cost.to_dict()
            if amount is None:
                known = False
            else:
                total += amount * count
                cost_dict["amount_usd"] = round(amount * count, 4)
            item: dict[str, Any] = {"beat_id": beat.id, "kind": "image", "prompt": payload["prompt"],
                                    "candidates": count, "estimate": cost_dict}
            if animate or beat.motion == "i2v" or "hero" in (beat.flags or []):
                if not project.video_model:
                    raise ValidationFailed("Pick a video model to animate hero beats.")
                duration = int(max(4, min(8, round(beat.duration or 5))))
                video_payload = {
                    "provider": project.video_provider,
                    "model": project.video_model,
                    "prompt": beat.prompt or beat.text,
                    "duration": duration,
                    "aspect_ratio": project.aspect or "16:9",
                    "project": project.name,
                    "character_id": self._video_character_id(project, beat),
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
            "needed": len(needed),
            "estimate": estimate.to_dict(),
            "beats": components,
            "confirm_required": True,
            "note": "Cheap stills first. Confirm before any paid image or i2v call.",
        }

    async def generate_beat_frames(
        self, name: str, *, confirm: bool = False, animate: bool = False, candidates: int | None = None
    ) -> dict[str, Any]:
        preview = await self.estimate_beat_frames(name, animate=animate, candidates=candidates)
        if not confirm:
            raise ValidationFailed(
                "Beat stills can spend money. Review the estimate and call again with confirm=true.",
                supported={"estimate": preview},
            )
        project = self.store.load(name)
        beats = flatten_beats(project.scenes)
        filled = []
        failed = []
        spent = 0.0
        for beat in camera_first_order(unique_image_beats(beats)):
            if beat.asset_id:
                continue
            payload = self._beat_image_payload(project, beat, beats)
            made, last_error, trimmed, cost, stopped = await self._make_candidates(
                payload, candidates_for(beat, candidates)
            )
            spent += cost
            if not made:
                if stopped is not None:
                    apply_reuse_assets(beats)
                    self.store.save(project)
                    raise stopped
                failed.append({"beat_id": beat.id, "error": last_error or "The image model returned no image."})
                continue
            _set_refs_trimmed(beat, trimmed)
            beat.candidates = made  # a re-run replaces the earlier set
            beat.asset_id = made[0]
            assets = [{"id": made[0]}]
            self.store.save(project)  # keep paid stills even if a later step stops the run
            if stopped is not None:
                # A spend cap (or similar) stopped the beat after some candidates were paid: keep them, then stop.
                apply_reuse_assets(beats)
                self.store.save(project)
                raise stopped
            hero = animate or beat.motion == "i2v" or "hero" in (beat.flags or [])
            if hero and project.video_model and assets:
                duration = int(max(4, min(8, round(beat.duration or 5))))
                job = await self.jobs.submit(
                    {
                        "provider": project.video_provider,
                        "model": project.video_model,
                        "prompt": beat.prompt or beat.text,
                        "duration": duration,
                        "aspect_ratio": project.aspect or "16:9",
                        "project": project.name,
                        "character_id": self._video_character_id(project, beat),
                        "style_id": project.style_id,
                        "first_frame_asset_id": assets[0]["id"],
                    }
                )
                extra = dict(project.extra or {})
                animate_jobs = dict(extra.get("animate_jobs") or {})
                animate_jobs[beat.id] = job.id
                extra["animate_jobs"] = animate_jobs
                project.extra = extra
            filled.append({"beat_id": beat.id, "asset_id": beat.asset_id})
        apply_reuse_assets(beats)
        self.store.save(project)
        return {"project": project.to_dict(), "filled": filled, "failed": failed, "spent_usd": spent,
                "estimate": preview["estimate"]}

    async def _make_candidates(
        self, payload: dict[str, Any], count: int
    ) -> tuple[list[str], str, bool, float, AtelierError | None]:
        """Generate `count` candidate stills: (asset ids made, last error, refs trimmed, spent USD, stopped).

        Candidate k uses a random base seed + k (never the character seed). A refused candidate is skipped so it
        cannot cost the ones already made. Any other AtelierError (a spend cap, say) stops the beat: no more
        candidates are made and the error comes back as `stopped` so the caller can link what was paid, then raise.
        """
        base_seed = random.randrange(1, 2**31 - 1)
        made: list[str] = []
        last_error = ""
        trimmed = False
        spent = 0.0
        stopped: AtelierError | None = None
        for k in range(count):
            try:
                image = await self.images.generate({**payload, "seed": base_seed + k})
            except ProviderError as exc:
                last_error = getattr(exc, "message", None) or str(exc)
                continue
            except AtelierError as exc:
                stopped = exc
                break
            trimmed = trimmed or bool(image.get("refs_trimmed"))
            spent += float(image.get("actual_cost") or 0)
            made.extend(a["id"] for a in (image.get("assets") or [])[:1])
        return made, last_error, trimmed, spent, stopped

    async def _cloud_still_request(
        self, name: str, beat_id: str, provider: str | None, model: str | None, candidates: int | None
    ) -> tuple[MontageProject, Any, dict[str, Any], int, dict[str, Any]]:
        project = self.store.load(name)
        beat = next((b for scene in project.scenes for b in scene.beats if b.id == beat_id), None)
        if beat is None:
            raise AtelierError("Няма такъв кадър.", code="not_found", status_code=404)
        if not provider or not model:
            raise ValidationFailed("Избери облачен модел.")
        payload = {**self._beat_image_payload(project, beat), "provider": provider, "model": model}
        _request, image_model, cost = await self.images.prepare(payload)
        if image_model.source == "local":
            raise ValidationFailed("Избери облачен модел.")
        count = max(1, min(3, int(candidates))) if candidates is not None else 1
        cost_dict = cost.to_dict()
        if cost.known and cost.amount_usd is not None:
            cost_dict["amount_usd"] = round(cost.amount_usd * count, 4)
        return project, beat, payload, count, cost_dict

    async def estimate_beat_still(
        self, name: str, beat_id: str, *, provider: str | None, model: str | None, candidates: int | None = None
    ) -> dict[str, Any]:
        _project, beat, _payload, count, cost = await self._cloud_still_request(name, beat_id, provider, model, candidates)
        return {"beat_id": beat.id, "provider": provider, "model": model, "candidates": count,
                "estimate": cost, "confirm_required": True}

    async def generate_beat_still(
        self,
        name: str,
        beat_id: str,
        *,
        provider: str | None,
        model: str | None,
        candidates: int | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Make one beat's still on a cloud model. Without `confirm` this only returns the estimate."""
        if not confirm:
            return await self.estimate_beat_still(name, beat_id, provider=provider, model=model, candidates=candidates)
        project, beat, payload, count, cost = await self._cloud_still_request(name, beat_id, provider, model, candidates)
        made, last_error, trimmed, spent, stopped = await self._make_candidates(payload, count)
        if not made:
            if stopped is not None:
                raise stopped
            raise ProviderError(last_error or "The image model returned no image.")
        _set_refs_trimmed(beat, trimmed)
        old_asset_id = beat.asset_id
        beat.candidates = [*beat.candidates, *made]
        beat.asset_id = made[0]
        beat.reuse_of = None
        follow_reuse(flatten_beats(project.scenes), beat.id, old_asset_id, beat.asset_id)
        extra = dict(project.extra or {})
        extra["cloud_image"] = {"provider": provider, "model": model}
        project.extra = extra
        self.store.save(project)
        if stopped is not None:
            raise stopped  # what was made is linked and saved above
        return {"project": self.store.load(name).to_dict(), "beat_id": beat.id, "asset_id": beat.asset_id,
                "candidates": beat.candidates, "spent_usd": spent, "estimate": cost}

    def _beat_image_payload(self, project: MontageProject, beat, beats: list | None = None) -> dict[str, Any]:
        refs = []
        bible = (project.extra or {}).get("bible") or {}
        loc = (bible.get("locations") or {}).get(beat.location_id or "")
        if isinstance(loc, dict) and loc.get("asset_id"):
            refs.append(loc["asset_id"])
        payload = {
            "provider": project.image_provider,
            "model": project.image_model,
            "prompt": beat.prompt or beat.text,
            "negative_prompt": NEGATIVE_STILL,
            "negative_prompt_optional": True,  # local flux models take none; skip it instead of failing
            "n": 1,
            "aspect_ratio": project.aspect or "16:9",
            "project": project.name,
            "character_id": None,
            "style_id": project.style_id,
            "reference_asset_ids": refs,
        }
        if not project.cast and not beat.cast:
            # Hero-only project: the locked hero, only in beats that show them (as before the beat cast).
            payload["character_id"] = self._hero_for_beat(project, beat)
            return payload
        cast = beat_cast(project, beat, self.images.consistency)
        if cast:
            payload["cast"] = cast
            anchor = camera_anchor(beats if beats is not None else flatten_beats(project.scenes), beat)
            if anchor is not None and anchor.asset_id:
                payload["camera_asset_id"] = anchor.asset_id
        return payload

    async def review(self, name: str, *, model: str | None = None, confirm: bool = False, lint_only: bool = False) -> dict[str, Any]:
        project = self.store.load(name)
        result = await review_project(
            project, self.llm, self.gallery, model=model, confirm=confirm, lint_only=lint_only
        )
        sheet = None
        if not lint_only:
            dest = self.paths.render_dir / project.name / "contact-sheet.png"
            path = contact_sheet(project, self.gallery, dest)
            if path:
                sheet = str(path)
                extra = dict(project.extra or {})
                extra["contact_sheet"] = sheet
                project.extra = extra
        self.store.save(project)
        return {**result, "contact_sheet": sheet, "project": project.to_dict()}

    def packaging(self, name: str) -> dict[str, Any]:
        project = self.store.load(name)
        return packaging_check(project)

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

    def busy(self, name: str) -> bool:
        """True while a render or narration job of this project is queued or running."""
        for job in self.db.active_jobs():
            if (job.kind or "") in {"render", "narrate"}:
                try:
                    if json.loads(job.params_json or "{}").get("project") == name:
                        return True
                except json.JSONDecodeError:
                    continue
        return False

    def delete_project(self, name: str) -> None:
        from app.errors import AtelierError

        if self.busy(name):
            raise AtelierError("Проектът се монтира или озвучава в момента. Изчакай да свърши, преди да го изтриеш.",
                               code="busy", status_code=409)
        self.store.delete(name)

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
                if self.on_final_render and not params.get("preview") and not params.get("shorts"):
                    try:
                        result["publish"] = self.on_final_render(name, progress=report)
                    except Exception as exc:  # the render is done; a failed copy must not fail it
                        result["publish_error"] = str(getattr(exc, "message", None) or exc)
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
