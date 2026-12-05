"""Music-video projects: song package in, estimate, confirm, then writer -> stills -> clips -> render."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from app.db import utcnow
from app.errors import AtelierError, ProviderError, ValidationFailed
from app.llm import is_custom_model, is_ollama_model
from app.musicvideo.analysis import (
    SHIFT_ALL_MAX,
    SHIFT_LINE_MAX,
    SongAnalysis,
    analyse,
    line_key,
    shift_lines,
    whisper_recogniser,
)
from app.musicvideo.lipsync import (FalLipsync, ModalLipsync, get_model as get_lipsync_model, lipsync_total,
                                    mark_singing, prepare_inputs)
from app.musicvideo.package import load_package
from app.musicvideo.render import render_clip, sync_report
from app.musicvideo.script import full_prompt, motion_prompt, write_script
from app.musicvideo.shots import MODES, Shot, fit_budget, fit_clip_seconds, plan_lyric_shots, plan_shots
from app.providers.fal import DEFAULT_I2V_MODEL
from app.storyboard import NEGATIVE_STILL

CLOUD_IMAGE = ("openrouter", "black-forest-labs/flux-3-image-klein")
CLOUD_VIDEO = ("fal", DEFAULT_I2V_MODEL)
SING_MODES = ("mixed", "singing", "story")  # how many sung lines get a singing close-up
# Same model family on the other host, used when the chosen video provider refuses a shot.
BACKUP_VIDEO = {"fal": ("novita", "MiniMax-H3-Max"), "novita": ("fal", DEFAULT_I2V_MODEL)}
WRITER_RESERVE_USD = 0.10  # a cloud writer call; the real bill is usually below this
ASPECTS = {"16x9": "16:9", "9x16": "9:16", "16:9": "16:9", "9:16": "9:16"}


def _probe_seconds(supported: Any) -> int:
    """Clip length to price a model with: 5 s, or the nearest length the model offers (shortest above 5 s first)."""
    options = sorted(int(d) for d in (supported or []) if int(d) > 0)
    if not options or 5 in options:
        return 5
    longer = [d for d in options if d > 5]
    return longer[0] if longer else options[-1]


def _fallback_option(value: Any) -> list[str] | None:
    """None = automatic backup; [] = no backup; [provider, model] = this backup."""
    if value in (False, "none", "off"):
        return []
    if isinstance(value, (list, tuple)) and len(value) == 2 and all(value):
        return [str(value[0]), str(value[1])]
    if isinstance(value, dict) and value.get("provider") and value.get("model"):
        return [str(value["provider"]), str(value["model"])]
    return None


def eta_seconds(data: dict[str, Any], now: float | None = None) -> int | None:
    """Time left, from this run's own pace (percent per second since it started). None until it can tell."""
    if data.get("status") != "running" or not data.get("run_started_at"):
        return None
    pct = float(data.get("pct") or 0)
    done = pct - float(data.get("run_started_pct") or 0)
    elapsed = (now or time.time()) - float(data["run_started_at"])
    if done < 3 or elapsed < 10:
        return None
    return int(max(0.0, (100.0 - pct) * elapsed / done))


def _slug(text: str) -> str:
    base = re.sub(r"[^\w-]+", "-", (text or "clip").lower(), flags=re.UNICODE).strip("-")[:40] or "clip"
    return f"{base}-{time.strftime('%Y%m%d-%H%M%S')}"


MODE_LABEL = {"stills": "кадри", "mixed": "смесен", "video": "видео", "lyrics": "текстов"}


def process_alive(pid: int) -> bool:
    """True while process `pid` runs. Never sends it a signal (os.kill(pid, 0) would end it on Windows)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def clip_file_name(data: dict[str, Any]) -> str:
    """Title, mode, aspect and the project's own stamp: two clips of one song never overwrite each other."""
    options = data["options"]
    mode = MODE_LABEL.get(options.get("mode_used") or options.get("mode"), "клип")
    stamp = data["name"].rsplit("-", 2)[-2:] if re.search(r"-\d{8}-\d{6}$", data["name"]) else [data["name"][-20:]]
    name = f"{data['title']} - клип {mode} {options['aspect'].replace(':', 'x')} {'-'.join(stamp)}.mp4"
    return re.sub(r'[<>:"/\\|?*]+', "", name).strip()


def key_stills(shots: list[Shot], limit: int = 5) -> list[Shot]:
    """The stills worth two pictures: the opening shot and the first still of each chorus."""
    picked: list[Shot] = []
    seen_sections: set[str] = set()
    for index, shot in enumerate(shots):
        if shot.motion == "video" or shot.sing:
            continue
        opening = index == 0
        chorus_start = shot.kind == "chorus" and shot.section_id not in seen_sections
        if shot.kind == "chorus":
            seen_sections.add(shot.section_id)
        if opening or chorus_start:
            picked.append(shot)
        if len(picked) >= limit:
            break
    return picked


PARALLAX_SHARE = 0.35  # a 2.5D move on every still is too much; about a third, never two in a row


def choose_parallax(shots: list[Shot], *, share: float = PARALLAX_SHARE, skip: set[str] | None = None) -> set[str]:
    """Which stills get the 2.5D move: wide / opening / closing shots and the first shot of each section first,
    long shots before short ones, quick chorus cuts last, never two neighbours."""
    skip = skip or set()
    candidates = [(i, s) for i, s in enumerate(shots) if s.id not in skip]
    if not candidates or share <= 0:
        return set()
    budget = max(1, round(len(candidates) * min(1.0, share)))

    def score(item: tuple[int, Shot]) -> float:
        index, shot = item
        first_of_section = index == 0 or shots[index - 1].section_id != shot.section_id
        value = shot.duration
        value += 3.0 if shot.kind in {"intro", "outro", "bridge", "instrumental"} else 0.0
        value += 2.0 if first_of_section else 0.0
        value += 1.5 if shot.camera in {"wide", "high angle", "tracking"} else 0.0
        value -= 2.0 if shot.kind == "chorus" and shot.duration < 3.0 else 0.0
        return value

    chosen: set[int] = set()
    for index, shot in sorted(candidates, key=score, reverse=True):
        if len(chosen) >= budget:
            break
        if index - 1 in chosen or index + 1 in chosen:
            continue
        chosen.add(index)
    return {shots[i].id for i in chosen}


class MusicVideoService:
    def __init__(self, runtime: Any) -> None:
        self.rt = runtime
        self.root = runtime.paths.data_dir / "musicvideo"
        self.root.mkdir(parents=True, exist_ok=True)
        self._tasks: dict[str, asyncio.Task] = {}
        self.recogniser = None  # set by tests; None = faster-whisper when a vocal stem exists
        self.lipsync_runner = None  # set by tests; None = by the model (fal.ai or own Modal server)
        self.depth_fn = None  # set by tests; None = Depth Anything V2 Small on the CPU
        self.vork = None  # set by tests; None = the Vork binary of the kit

    # ------------------------------------------------------------ storage
    def _file(self, name: str) -> Path:
        if not re.fullmatch(r"[\w-]{1,80}", name or "", flags=re.UNICODE):
            raise ValidationFailed("Invalid clip project name.")
        return self.root / name / "project.json"

    def load(self, name: str) -> dict[str, Any]:
        path = self._file(name)
        if not path.is_file():
            raise AtelierError(f"Clip project '{name}' not found.", code="not_found", status_code=404)
        data = json.loads(path.read_text(encoding="utf-8"))
        pid = data.get("run_pid")
        elsewhere = isinstance(pid, int) and pid != os.getpid() and process_alive(pid)  # e.g. a CLI `confirm`
        if data.get("status") == "running" and name not in self._tasks and not elsewhere:
            data["status"], data["stage"] = "interrupted", "спря преди края; потвърди отново, за да продължи"
        return data

    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        path = self._file(data["name"])
        path.parent.mkdir(parents=True, exist_ok=True)
        data["updated_at"] = utcnow()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
        return data

    def list(self) -> list[dict[str, Any]]:
        out = []
        for path in sorted(self.root.glob("*/project.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                data = self.load(path.parent.name)
            except Exception:
                continue
            out.append(self.public(data, brief=True))
        return out

    def public(self, data: dict[str, Any], *, brief: bool = False) -> dict[str, Any]:
        keys = ["name", "title", "status", "stage", "pct", "options", "estimate", "spent_usd", "outputs",
                "sync_report", "error", "created_at", "updated_at", "warnings", "needs_render", "lyric_shift"]
        out = {k: data.get(k) for k in keys}
        out["project"] = data["name"]
        out["eta_seconds"] = eta_seconds(data)
        if not brief:
            out["script"] = data.get("script")
            out["shots"] = data.get("shots")
            analysis = data.get("analysis") or {}
            out["sections"] = analysis.get("sections")
            out["song"] = data.get("song")
            out["timeline"] = {k: analysis.get(k) for k in ("duration", "bpm", "beats_per_bar", "bar_seconds", "bars",
                                                            "bar_energy", "lyric_source")}
        return out

    # ------------------------------------------------------------ create + estimate
    def _options(self, raw: dict[str, Any]) -> dict[str, Any]:
        mode = str(raw.get("mode") or "mixed")
        if mode not in MODES:
            raise ValidationFailed(f"mode must be one of {', '.join(MODES)}")
        aspect = ASPECTS.get(str(raw.get("aspect") or "16x9"))
        if not aspect:
            raise ValidationFailed("aspect must be 16x9 or 9x16")
        local = bool(raw.get("local_only"))
        settings = self.rt.settings.current
        if local:
            image = (raw.get("image_provider") or settings.default_image_provider or "comfyui",
                     raw.get("image_model") or settings.default_image_model)
        else:
            image = (raw.get("image_provider") or CLOUD_IMAGE[0], raw.get("image_model") or CLOUD_IMAGE[1])
        video = (raw.get("video_provider") or CLOUD_VIDEO[0], raw.get("video_model") or CLOUD_VIDEO[1])
        writer = str(raw.get("writer_model") or "").strip()
        if not writer:
            tiers = settings.writer_tiers or {}
            writer = tiers.get("local") if local else tiers.get(settings.writer_default_tier or "good")
        budget = raw.get("budget_usd")
        budget = float(budget) if budget not in (None, "") else None
        if budget is not None and budget < 0:
            raise ValidationFailed("budget_usd cannot be negative")
        return {"mode": mode, "aspect": aspect, "local_only": local, "lyrics_on_screen": bool(raw.get("lyrics_on_screen")),
                "budget_usd": budget, "notes": str(raw.get("notes") or "")[:2000], "hd": bool(raw.get("hd")),
                "image_provider": image[0], "image_model": image[1], "video_provider": video[0],
                "video_model": video[1], "video_fallback": _fallback_option(raw.get("video_fallback")),
                "writer_model": writer or "", "listen_to_mix": bool(raw.get("listen_to_mix")),
                "lipsync_model": str(raw.get("lipsync_model") or "").strip(),
                "lipsync_max": max(0, min(20, int(raw.get("lipsync_max") or 6))),
                "sing_mode": self._sing_mode(raw.get("sing_mode")),
                "singer_id": self._singer_id(raw.get("singer_id")),
                "still_motion": self._still_motion(raw.get("still_motion")),
                "pick_two": raw.get("pick_two", True) is not False,
                "parallax_share": max(0.0, min(1.0, float(raw.get("parallax_share") if raw.get("parallax_share")
                                                         not in (None, "") else PARALLAX_SHARE)))}

    @staticmethod
    def _sing_mode(value: Any) -> str:
        """mixed: up to lipsync_max sung lines sing; singing: every sung line; story: none."""
        mode = str(value or "").strip() or "mixed"
        if mode not in SING_MODES:
            raise ValidationFailed("sing_mode must be mixed, singing or story")
        return mode

    def _singer_id(self, value: Any) -> str:
        """A character marked as a singer, or "" for no constant singer."""
        singer = str(value or "").strip()
        if singer:
            self.rt.consistency.get_singer(singer)
        return singer

    def _live_singer(self, singer_id: str | None):
        """The chosen singer if it is still in the library; a deleted one means no constant singer."""
        if not singer_id:
            return None
        try:
            return self.rt.consistency.get_singer(singer_id)
        except ValidationFailed:
            return None

    @staticmethod
    def _singer_brief(singer) -> dict[str, str] | None:
        if singer is None:
            return None
        return {"name": singer.name, "voice": str(singer.profile.get("voice") or ""), "look": singer.description}

    @staticmethod
    def _still_motion(value: Any) -> str:
        """parallax (2.5D, needs the depth model on disk) or kenburns. Default: parallax when it can run."""
        from app.parallax import model_available

        wanted = str(value or "").strip() or ("parallax" if model_available() else "kenburns")
        if wanted not in {"parallax", "kenburns"}:
            raise ValidationFailed("still_motion must be parallax or kenburns")
        if wanted == "parallax" and not model_available():
            raise ValidationFailed("2.5D паралаксът иска модела Depth Anything V2 Small (~100 MB), който още не е свален.")
        return wanted

    async def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        song_dir = payload.get("song_dir")
        if not song_dir:
            raise ValidationFailed("song_dir is required (the folder MeloForge exported).")
        options = self._options(payload)
        if options["mode"] in ("mixed", "video") and not options["local_only"]:
            await self._require_first_frame(options["video_provider"], options["video_model"])
        package = load_package(song_dir)
        recogniser = self.recogniser or (whisper_recogniser() if (package.vocals or options["listen_to_mix"]) else None)
        analysis = await asyncio.to_thread(analyse, package, ffmpeg_binary=self.rt.ffmpeg.binary,
                                           recogniser=recogniser, listen_to_mix=options["listen_to_mix"])
        warnings = list(analysis.warnings)
        mode = options["mode"]
        if options["local_only"] and mode not in ("stills", "lyrics"):
            warnings.append("Безплатният режим няма видео модел: всички кадри са неподвижни.")
            mode = "stills"
        if mode == "lyrics":
            from app.vork_engine import Vork

            ok, why = Vork().available()
            if not ok:
                raise ValidationFailed(f"Lyrics clip иска Vork: {why}")
            if not any(l.words for s in analysis.sections for l in s.lines):
                warnings.append("Пакетът няма времена на отделните думи; думите се разпределят в реда по дължина.")
            options.update(lipsync_model="", pick_two=False, still_motion="kenburns",
                           lyrics_on_screen=payload.get("lyrics_on_screen", True) is not False)  # words are the point
            shots = plan_lyric_shots(analysis, portrait=options["aspect"] == "9:16")
        else:
            shots = plan_shots(analysis, mode)
        if options["sing_mode"] == "story" and options["lipsync_model"]:
            options["lipsync_model"] = ""
            warnings.append("Режим „Само история“: без пеещи кадри.")
        elif options["sing_mode"] == "singing" and not options["lipsync_model"] and mode != "lyrics":
            warnings.append("„Само пеене“ иска модел за движение на устата; без него няма пеещи кадри.")
        if options["lipsync_model"]:
            model = get_lipsync_model(self.rt.paths, options["lipsync_model"])
            if model.provider == "local":
                raise ValidationFailed(f"{model.name} още не е инсталиран на този компютър.")
            if options["local_only"]:
                warnings.append("Безплатният режим не ползва облачен синхрон на устните; пеещите кадри са изключени.")
                options["lipsync_model"] = ""
            elif not (package.vocals or analysis.lyric_source != "estimate"):
                warnings.append("Няма отделен глас: синхронът на устните ще следва целия микс и може да е неточен.")
        if options["lipsync_model"]:
            every_line = sum(len(s.lines) for s in analysis.sections)
            shots = mark_singing(shots, analysis, every_line if options["sing_mode"] == "singing" else options["lipsync_max"])
            if options["sing_mode"] == "singing":
                warnings.append(f"„Само пеене“: {sum(s.sing for s in shots)} пеещи кадъра по изпетите редове.")
        if options["pick_two"]:
            for shot in key_stills(shots):
                shot.pick = True
        if options["still_motion"] == "parallax" and mode != "lyrics":
            planned = choose_parallax(shots, share=options["parallax_share"],
                                      skip={s.id for s in shots if s.sing or s.motion == "video"})
            for shot in shots:
                shot.still_motion = "parallax" if shot.id in planned else ""
        name = str(payload.get("name") or "") or _slug(package.title)
        data = {
            "name": name, "title": package.title, "created_at": utcnow(), "status": "needs_confirm",
            "stage": "чака потвърждение", "pct": 0, "options": {**options, "mode_used": mode},
            "song": package.to_dict(), "analysis": analysis.to_dict(), "shots": [s.to_dict() for s in shots],
            "script": None, "spent_usd": 0.0, "outputs": {}, "sync_report": None, "error": None, "warnings": warnings,
        }
        data["estimate"] = await self._estimate(data, shots)
        self.save(data)
        return self.public(data)

    async def _require_first_frame(self, provider: str, model_id: str) -> None:
        """Clip shots start from a picture; a text-only model would fail mid-clip after paying for stills."""
        try:
            model = await self.rt.registry.resolve_model(provider, model_id)
        except AtelierError:
            return  # unknown here; the estimate reports it
        if "first_frame" not in (model.supported_frame_images or []):
            raise ValidationFailed(f"Видео моделът {model_id} не приема начален кадър; избери друг.")

    async def _per_second(self, provider: str, model: Any) -> float | None:
        """Price per second, probed with a clip length and shape this model accepts (not every model does 5 s)."""
        seconds = _probe_seconds(model.supported_durations)
        ratios = [str(r) for r in (model.supported_aspect_ratios or [])]
        aspect = "16:9" if not ratios or "16:9" in ratios else ratios[0]
        payload = {"provider": provider, "model": model.id, "prompt": "x", "duration": seconds, "aspect_ratio": aspect}
        try:
            _req, _model, cost = await self.rt.service.prepare_request(payload)
        except Exception:  # noqa: BLE001 — an unpriceable model is left out, never fails the list
            return None
        return round(cost.amount_usd / seconds, 4) if cost.known and cost.amount_usd is not None else None

    async def video_models(self) -> list[dict[str, Any]]:
        """Image-to-video models a clip can use right now: they take a first frame, their provider has a key and
        their price is known (an unknown estimate can never be confirmed). The default (CLOUD_VIDEO when listed)
        comes first, the rest cheapest first."""
        items: list[dict[str, Any]] = []
        for provider_id in self.rt.registry.ids():
            try:
                provider = self.rt.registry.get(provider_id)
                if not provider.has_key():
                    continue
                models = await self.rt.registry.list_models(provider_id)
            except Exception:  # noqa: BLE001 — one broken provider never empties the list
                continue
            note = next(iter(getattr(provider, "warnings", None) or []), "")
            for model in models:
                if "first_frame" not in (model.supported_frame_images or []):
                    continue
                per_second = await self._per_second(provider_id, model)
                if per_second is None:
                    continue
                items.append({"provider": provider_id, "model": model.id, "label": f"{model.name} · {provider_id}",
                              "usd_per_second": per_second, "default": False, "note": str(note)})
        items.sort(key=lambda m: (m["usd_per_second"], m["label"]))
        default = next((m for m in items if (m["provider"], m["model"]) == CLOUD_VIDEO), items[0] if items else None)
        if default:
            default["default"] = True
            items.remove(default)
            items.insert(0, default)
        return items

    async def _unit_costs(self, options: dict[str, Any]) -> tuple[float | None, float | None]:
        image_payload = {"provider": options["image_provider"], "model": options["image_model"], "prompt": "x", "n": 1,
                         "aspect_ratio": options["aspect"]}
        _req, _model, still = await self.rt.image_service.prepare(image_payload)
        still_cost = still.amount_usd if still.known else None
        per_second = 0.0
        if options.get("mode_used", options["mode"]) not in ("stills", "lyrics"):
            seconds = _probe_seconds(await self._supported_durations(options))
            video_payload = {"provider": options["video_provider"], "model": options["video_model"], "prompt": "x",
                             "duration": seconds, "aspect_ratio": options["aspect"]}
            _vreq, _vmodel, video = await self.rt.service.prepare_request(video_payload)
            per_second = (video.amount_usd / seconds) if video.known and video.amount_usd is not None else None
        return still_cost, per_second

    async def _video_routes(self, options: dict[str, Any]) -> list[tuple[str, str]]:
        """The chosen video model first, then a backup on the other cloud provider if it has a key."""
        routes = [(options["video_provider"], options["video_model"])]
        fallback = options.get("video_fallback")
        if fallback is None:
            fallback = BACKUP_VIDEO.get(options["video_provider"])
        if fallback and tuple(fallback) not in routes:
            try:
                if self.rt.registry.get(fallback[0]).has_key():
                    routes.append((str(fallback[0]), str(fallback[1])))
            except AtelierError:
                pass
        return routes

    async def _submit_shot(self, data: dict[str, Any], shot: Shot, script: Any, jobs: Any, dead: set[str],
                           *, failure: str = "") -> bool:
        """Send one moving shot to the first host that takes it: the chosen one, then the backup
        (fal <-> Novita). Only when all refuse or the budget is gone does it stay a moving still."""
        options = data["options"]
        reason = failure or "няма видео доставчик"
        for provider_id, model_id in await self._video_routes(options):
            if provider_id in dead:
                continue
            payload = {"provider": provider_id, "model": model_id, "prompt": motion_prompt(shot, script),
                       "duration": await self._route_seconds(provider_id, model_id, shot.video_seconds),
                       "aspect_ratio": options["aspect"], "first_frame_asset_id": shot.asset_id,
                       "project": f"clip-{data['name']}"}
            try:
                _req, _model, cost = await jobs.prepare_request(payload)
            except AtelierError as exc:
                reason = f"{provider_id}: {getattr(exc, 'message', None) or exc}"[:300]
                continue
            left = self._budget_left(data)
            if left is not None and (cost.amount_usd or 0) > left + 1e-9:
                reason = "бюджетът свърши; остава неподвижен кадър"
                continue
            try:
                job = await jobs.submit(payload)
            except AtelierError as exc:
                reason = f"{provider_id}: {getattr(exc, 'message', None) or exc}"[:300]
                continue
            shot.video_job_id = job.id
            if provider_id != options["video_provider"] or failure:
                shot.error = f"видео от {provider_id} (резерва; {reason})"[:300]
            data["spent_usd"] = round(float(data.get("spent_usd") or 0) + float(cost.amount_usd or 0), 5)
            return True
        shot.motion, shot.error = "still", reason
        return False

    async def _route_seconds(self, provider_id: str, model_id: str, wanted: int) -> int:
        """The shortest clip this model offers that still covers the shot (else its longest)."""
        supported = await self._supported_durations({"video_provider": provider_id, "video_model": model_id})
        options = sorted(int(d) for d in supported if int(d) > 0)
        if not options:
            return wanted
        longer = [d for d in options if d >= wanted]
        return longer[0] if longer else options[-1]

    async def _supported_durations(self, options: dict[str, Any]) -> list[int]:
        try:
            provider = self.rt.registry.get(options["video_provider"])
            model = await provider.get_model(options["video_model"])
        except Exception:
            return []
        return list(getattr(model, "supported_durations", None) or [])

    async def _estimate(self, data: dict[str, Any], shots: list[Shot]) -> dict[str, Any]:
        options = data["options"]
        if options.get("mode_used", options["mode"]) not in ("stills", "lyrics"):
            fit_clip_seconds(shots, await self._supported_durations(options))
        still_cost, per_second = await self._unit_costs(options)
        writer = 0.0 if (not options["writer_model"] or is_ollama_model(options["writer_model"]) or is_custom_model(options["writer_model"])) else WRITER_RESERVE_USD
        if still_cost is None or per_second is None:
            data["shots"] = [s.to_dict() for s in shots]
            return {"known": False, "amount_usd": None, "reason": "A model has no known price.", "breakdown": []}
        if options.get("mode_used") == "lyrics":
            return self._lyric_estimate(data, shots, still_cost, writer)
        singing = [s for s in shots if s.sing]
        lip_cost = 0.0
        if singing and options.get("lipsync_model"):
            model = get_lipsync_model(self.rt.paths, options["lipsync_model"])
            lip_cost = lipsync_total(model, [s.duration for s in singing])
        extra_pictures = sum(1 for s in shots if s.pick) * still_cost
        total, downgraded = fit_budget(shots, still_cost=still_cost, video_cost_per_second=per_second,
                                       fixed_cost=writer + lip_cost + extra_pictures, budget=options["budget_usd"])
        data["shots"] = [s.to_dict() for s in shots]
        moving = [s for s in shots if s.motion == "video"]
        breakdown = [
            {"item": "writer", "model": options["writer_model"], "usd": round(writer, 4)},
            {"item": "stills", "count": len(shots), "unit_usd": round(still_cost, 5), "usd": round(still_cost * len(shots), 4),
             "model": options["image_model"]},
            {"item": "video clips", "count": len(moving), "seconds": sum(s.video_seconds for s in moving),
             "unit_usd_per_second": round(per_second, 4), "usd": round(per_second * sum(s.video_seconds for s in moving), 4),
             "model": options["video_model"] if moving else None},
        ]
        if extra_pictures:
            breakdown.append({"item": "second pictures", "count": sum(1 for s in shots if s.pick),
                              "usd": round(extra_pictures, 4), "model": options["image_model"]})
        if singing:
            breakdown.append({"item": "lip-sync", "count": len(singing), "seconds": round(sum(s.duration for s in singing), 1),
                              "usd": round(lip_cost, 4), "model": options["lipsync_model"]})
        over = options["budget_usd"] is not None and total > options["budget_usd"] + 1e-9
        estimate = {"known": True, "amount_usd": round(total, 4), "breakdown": breakdown, "downgraded_to_stills": downgraded,
                    "budget_usd": options["budget_usd"], "fits_budget": not over}
        if over:
            estimate["reason"] = "Even with every shot as a still the clip costs more than the budget."
        return estimate

    def _lyric_estimate(self, data: dict[str, Any], shots: list[Shot], still_cost: float, writer: float) -> dict[str, Any]:
        """A lyrics clip pays only for its few pictures (each reused); motion and words are made locally by Vork."""
        options = data["options"]
        looks = len({s.look for s in shots})
        total = writer + still_cost * looks
        data["shots"] = [s.to_dict() for s in shots]
        breakdown = [{"item": "writer", "model": options["writer_model"], "usd": round(writer, 4)},
                     {"item": "pictures", "count": looks, "unit_usd": round(still_cost, 5), "usd": round(still_cost * looks, 4),
                      "model": options["image_model"]},
                     {"item": "motion and words (Vork, local)", "count": len(shots), "usd": 0.0}]
        over = options["budget_usd"] is not None and total > options["budget_usd"] + 1e-9
        estimate = {"known": True, "amount_usd": round(total, 4), "breakdown": breakdown, "downgraded_to_stills": [],
                    "budget_usd": options["budget_usd"], "fits_budget": not over}
        if over:
            estimate["reason"] = "The pictures of this lyrics clip cost more than the budget."
        return estimate

    # ------------------------------------------------------------ run
    async def confirm(self, name: str, *, wait: bool = False) -> dict[str, Any]:
        data = self.load(name)
        if name in self._tasks and not self._tasks[name].done():
            return self.public(data)
        if data.get("status") == "done":
            return self.public(data)
        estimate = data.get("estimate") or {}
        if estimate.get("known") is False:
            raise ValidationFailed("The estimate is unknown; pick models with known prices first.")
        if estimate.get("fits_budget") is False:
            raise ValidationFailed(estimate.get("reason") or "The clip does not fit the budget.")
        data["status"], data["stage"], data["error"] = "running", "започвам", None
        data["run_started_at"] = time.time()
        data["run_started_pct"] = int(data.get("pct") or 0)
        data["run_pid"] = os.getpid()
        self.save(data)
        task = asyncio.create_task(self._run(name), name=f"musicvideo-{name}")
        self._tasks[name] = task
        if wait:
            await task
        return self.public(self.load(name))

    def _progress(self, data: dict[str, Any], pct: int, stage: str) -> None:
        data["pct"], data["stage"] = int(pct), stage
        self.save(data)

    async def _run(self, name: str) -> None:
        data = self.load(name)
        try:
            await self._run_steps(data)
            data["status"], data["stage"], data["pct"] = "done", "готово", 100
            self.save(data)
            publisher = getattr(self.rt, "publisher", None)
            if publisher:
                try:
                    await asyncio.to_thread(publisher.publish_clip, name)
                    data = self.load(name)
                except Exception as exc:  # the clip is done; a failed copy is only a warning
                    data["warnings"] = [*(data.get("warnings") or []), f"Папката за публикуване не стана: {exc}"]
        except Exception as exc:
            data["status"], data["stage"] = "failed", "грешка"
            data["error"] = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"
        finally:
            self.save(data)
            self._tasks.pop(name, None)

    def _lipsync_runner_for(self, model, aspect: str):
        """The engine for a lip-sync model: a test double when set, else fal.ai or the own Modal server."""
        if self.lipsync_runner is not None:
            return self.lipsync_runner
        if model.provider == "modal":
            return ModalLipsync(self.rt.secrets.get("modal-lipsync") or "", aspect=aspect)
        return FalLipsync(self.rt.secrets.get("fal") or "")

    async def _lipsync(self, data: dict[str, Any], shots: list[Shot], package) -> None:
        """Singing close-ups: each sing shot's picture moved to its line of the vocal stem."""
        options = data["options"]
        singing = [s for s in shots if s.sing and not (s.lipsync_path and Path(s.lipsync_path).is_file())]
        if not singing or not options.get("lipsync_model"):
            return
        model = get_lipsync_model(self.rt.paths, options["lipsync_model"])
        runner = self._lipsync_runner_for(model, options["aspect"])
        voice = package.vocals or package.audio
        for index, shot in enumerate(singing):
            cost = model.cost(shot.duration) + (model.startup_usd if index == 0 else 0.0)
            left = self._budget_left(data)
            if left is not None and cost > left + 1e-9:
                shot.error = "бюджетът свърши; кадърът остава без синхрон на устните"
                continue
            self._progress(data, 80, f"синхрон на устните {index + 1}/{len(singing)}")
            picture, is_video = ((Path(shot.video_path), True) if shot.video_path
                                 else (Path(self.rt.gallery.get(shot.asset_id).path), False))
            work = self.root / data["name"] / "lipsync" / shot.id
            try:
                face, audio = await asyncio.to_thread(
                    prepare_inputs, self.rt.ffmpeg.binary, model, picture=picture, picture_is_video=is_video,
                    voice=Path(voice), start=shot.start, seconds=shot.duration, aspect=options["aspect"], work=work)
                result = await runner.run(model, face, audio, work / "lipsync.mp4")
            except Exception as exc:  # the shot falls back to its picture
                shot.error = f"синхрон на устните: {getattr(exc, 'message', None) or exc}"[:300]
                continue
            shot.lipsync_path = str(result)
            data["spent_usd"] = round(float(data.get("spent_usd") or 0) + cost, 5)
            self._record_spend(provider=model.provider, model=model.id, cost=cost, what=f"lip-sync {data['name']} {shot.id}",
                               output=str(result))
            data["shots"] = [s.to_dict() for s in shots]
            self.save(data)

    async def _parallax(self, data: dict[str, Any], shots: list[Shot]) -> dict[str, Path]:
        """Every still shot as a 2.5D camera move of exactly its frame count. Free, on the CPU."""
        options = data["options"]
        if options.get("still_motion") != "parallax":
            return {}
        from app.musicvideo.render import FPS, SIZES, SIZES_HD, frame_plan
        from app.parallax import DepthEstimator, move_for, render_parallax

        width, height = (SIZES_HD if options.get("hd") else SIZES).get(options["aspect"], SIZES["16:9"])
        frames = frame_plan(shots)
        estimator = self.depth_fn or DepthEstimator("cpu")
        out: dict[str, Path] = {}
        moving = {s.id for s in shots
                  if (s.lipsync_path and Path(s.lipsync_path).is_file()) or (s.motion == "video" and s.video_path)}
        chosen = choose_parallax(shots, share=float(options.get("parallax_share") or PARALLAX_SHARE), skip=moving)
        still = [(i, s) for i, s in enumerate(shots) if s.id in chosen]
        for shot in shots:
            shot.still_motion = "parallax" if shot.id in chosen else ""
        folder = self.root / data["name"] / "parallax"
        folder.mkdir(parents=True, exist_ok=True)
        for n, (index, shot) in enumerate(still):
            self._progress(data, 81, f"2.5D движение {n + 1}/{len(still)}")
            dest = folder / f"{shot.id}-{frames[index]}-{shot.asset_id}.mp4"
            if not dest.is_file():
                try:
                    picture = Path(self.rt.gallery.get(shot.asset_id).path)
                    await asyncio.to_thread(
                        render_parallax, picture, dest, frames=frames[index], width=width, height=height, fps=FPS,
                        move=move_for(index, shot.kind), strength=0.85,
                        depth_fn=estimator, ffmpeg_binary=self.rt.ffmpeg.binary)
                except Exception as exc:  # that shot keeps the plain Ken Burns move
                    shot.error = f"2.5D: {exc}"[:200]
                    continue
            out[shot.id] = dest
        return out

    def _record_spend(self, *, provider: str, model: str, cost: float, what: str, output: str | None = None) -> None:
        """Calls made outside the job service still belong in the spend log."""
        import uuid

        from app.schemas import JobRecord

        now = utcnow()
        self.rt.db.insert_job(JobRecord(id=uuid.uuid4().hex[:12], provider=provider, model=model, prompt=what,
                                        status="completed", kind="lipsync", params_json="{}", estimated_cost=cost, estimated_known=1,
                                        actual_cost=cost, output_path=output, completed_at=now))

    # ------------------------------------------------------------ one shot at a time
    async def redo_estimate(self, name: str, shot_id: str) -> dict[str, Any]:
        data = self.load(name)
        shot = next((Shot.from_dict(s) for s in data["shots"] if s["id"] == shot_id), None)
        if shot is None:
            raise ValidationFailed(f"No shot {shot_id}.")
        options = data["options"]
        still_cost, per_second = await self._unit_costs(options)
        cost = (still_cost or 0) * (2 if shot.pick else 1)
        parts = [{"item": "stills", "count": 2 if shot.pick else 1, "usd": round(cost, 4)}]
        if shot.motion == "video" and per_second:
            parts.append({"item": "video clips", "count": 1, "usd": round(per_second * shot.video_seconds, 4)})
            cost += per_second * shot.video_seconds
        if shot.sing and options.get("lipsync_model"):
            lip = lipsync_total(get_lipsync_model(self.rt.paths, options["lipsync_model"]), [shot.duration])
            parts.append({"item": "lip-sync", "count": 1, "usd": round(lip, 4)})
            cost += lip
        return {"shot": shot_id, "amount_usd": round(cost, 4), "breakdown": parts,
                "note": "Само този кадър се прави наново; после монтажът се обновява сам, безплатно."}

    async def redo_shot(self, name: str, shot_id: str, *, note: str = "", confirm: bool = False,
                        wait: bool = False, prompt: str | None = None) -> dict[str, Any]:
        estimate = await self.redo_estimate(name, shot_id)
        if not confirm:
            return {**estimate, "confirm_required": True}
        data = self.load(name)
        if data.get("status") == "running":
            raise ValidationFailed("Клипът още работи; изчакай да свърши.")
        for item in data["shots"]:
            if item["id"] == shot_id:
                item.update({"asset_id": None, "alternatives": [], "video_path": None, "video_job_id": None,
                             "lipsync_path": None, "error": None, "note": str(note or "")[:300]})
                if prompt is not None and prompt.strip():
                    item["prompt"] = prompt.strip()[:1200]  # the user's own description replaces the writer's
        budget = data["options"].get("budget_usd")
        if budget is not None:  # this one shot is paid on top of the clip's own budget
            data["options"]["budget_usd"] = round(float(data.get("spent_usd") or 0) + estimate["amount_usd"] + 1e-6, 5)
        data["status"] = "interrupted"
        self.save(data)
        return await self.confirm(name, wait=wait)

    async def pick_picture(self, name: str, shot_id: str, asset_id: str) -> dict[str, Any]:
        data = self.load(name)
        if data.get("status") == "running":
            raise ValidationFailed("Клипът още работи; изчакай да свърши.")
        for item in data["shots"]:
            if item["id"] == shot_id:
                if asset_id not in (item.get("alternatives") or []):
                    raise ValidationFailed("Тази картина не е от двете за избор.")
                item["asset_id"] = asset_id
                break
        else:
            raise ValidationFailed(f"No shot {shot_id}.")
        data["needs_render"] = True
        self.save(data)
        return self.public(data)

    def delete(self, name: str) -> dict[str, Any]:
        """Remove a clip project and its video in Atelier's output folder.
        The ready-to-publish copy in Videos\\Atelier is the user's library and is never touched here."""
        import shutil

        data = self.load(name)
        if name in self._tasks and not self._tasks[name].done():
            raise ValidationFailed("Клипът още се прави; изчакай да свърши, преди да го изтриеш.")
        removed = []
        video = Path(str((data.get("outputs") or {}).get("video") or ""))
        output_root = Path(self.rt.settings.current.output_dir or self.rt.paths.output_dir).resolve()
        others = {str((c.get("outputs") or {}).get("video") or "") for c in self.list() if c["project"] != name}
        if video.is_file() and output_root in video.resolve().parents and str(video) not in others:
            video.unlink()
            removed.append(str(video))
        folder = (self.root / name).resolve()
        if self.root.resolve() in folder.parents and folder.is_dir():
            shutil.rmtree(folder)
            removed.append(str(folder))
        kept = (data.get("outputs") or {}).get("publish_folder")
        return {"deleted": name, "removed": removed, "kept_publish_folder": kept}

    async def rerender(self, name: str, *, wait: bool = False) -> dict[str, Any]:
        """Put the clip together again from the pictures it has (free, on the CPU)."""
        data = self.load(name)
        if data.get("status") == "running":
            return self.public(data)
        data["status"], data["needs_render"] = "interrupted", False
        self.save(data)
        return await self.confirm(name, wait=wait)

    # ------------------------------------------------------------ fixes (free: nothing is generated again)
    @staticmethod
    def effective_analysis(data: dict[str, Any]) -> SongAnalysis:
        """The song analysis with the user's text timing fix applied (the stored analysis stays as heard)."""
        return shift_lines(SongAnalysis.from_dict(data["analysis"]), data.get("lyric_shift"))

    async def set_lyric_shift(self, name: str, *, all_seconds: float = 0.0, lines: dict[str, float] | None = None,
                              rerender: bool = False, wait: bool = False) -> dict[str, Any]:
        """Move the whole text and/or single lines in time; with ``rerender`` the clip is put together again
        from the pictures and videos it already has."""
        data = self.load(name)
        if data.get("status") == "running":
            raise ValidationFailed("Клипът още се прави; изчакай да свърши.")
        analysis = SongAnalysis.from_dict(data["analysis"])
        known = {line_key(s, i) for s in analysis.sections for i in range(len(s.lines))}
        lines = {str(k): round(float(v), 3) for k, v in (lines or {}).items() if float(v)}
        if abs(float(all_seconds)) > SHIFT_ALL_MAX:
            raise ValidationFailed(f"Целият текст може да се мести най-много с {SHIFT_ALL_MAX:.0f} s.")
        unknown = sorted(set(lines) - known)
        if unknown:
            raise ValidationFailed(f"Няма такъв ред в клипа: {', '.join(unknown)}")
        if any(abs(v) > SHIFT_LINE_MAX for v in lines.values()):
            raise ValidationFailed(f"Един ред може да се мести най-много с {SHIFT_LINE_MAX:.0f} s.")
        data["lyric_shift"] = {"all": round(float(all_seconds), 3), "lines": lines}
        data["needs_render"] = data.get("status") == "done"
        self.save(data)
        if rerender and data.get("status") in ("done", "interrupted", "failed"):
            return await self.rerender(name, wait=wait)
        return self.public(self.load(name))

    async def replace_audio(self, name: str, song_dir: str) -> dict[str, Any]:
        """Put another version of the song (e.g. a MeloForge voice swap) into the finished clip: only the
        sound is replaced, the picture is copied as it is and the analysis is kept. The new song must be
        as long as the clip, or the text and cuts would no longer fit it."""
        data = self.load(name)
        video = Path(str((data.get("outputs") or {}).get("video") or ""))
        if data.get("status") != "done" or not video.is_file():
            raise ValidationFailed("Звукът се сменя само на готов клип.")
        package = load_package(song_dir)
        clip_seconds = float(data["analysis"]["duration"])
        song_seconds = await asyncio.to_thread(self.rt.ffmpeg.probe_duration, package.audio)
        if abs(song_seconds - clip_seconds) > max(0.5, clip_seconds * 0.01):
            raise ValidationFailed(f"Новата песен е {song_seconds:.1f} s, а клипът е {clip_seconds:.1f} s; "
                                   "сменя се само със същата песен с друг глас.")
        temp = video.with_name(video.stem + ".new-audio.mp4")
        await asyncio.to_thread(self.rt.ffmpeg.ffmpeg, [
            "-i", str(video), "-i", str(package.audio), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
            "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-t", f"{clip_seconds:.3f}", "-movflags", "+faststart",
            str(temp)], timeout=max(300.0, clip_seconds * 4))
        temp.replace(video)
        data["song"] = {**package.to_dict(), "replaced_from": (data.get("song") or {}).get("folder")}
        self.save(data)
        out = self.public(self.load(name))
        publisher = getattr(self.rt, "publisher", None)
        if publisher:  # the publish folder gets the new voice too, in the background (Shorts take minutes)
            out["publish_job"] = publisher.start_job(project=name)
        return out

    def _budget_left(self, data: dict[str, Any]) -> float | None:
        budget = data["options"].get("budget_usd")
        return None if budget is None else budget - float(data.get("spent_usd") or 0)

    async def _run_steps(self, data: dict[str, Any]) -> None:
        options = data["options"]
        package = load_package(data["song"]["folder"])
        analysis = self.effective_analysis(data)
        shots = [Shot.from_dict(s) for s in data["shots"]]
        images, jobs, gallery = self.rt.image_service, self.rt.service, self.rt.gallery
        if options.get("mode_used") == "lyrics":
            await self._run_lyrics(data, package, analysis, shots)
            return

        singer = self._live_singer(options.get("singer_id"))
        if not data.get("script"):
            self._progress(data, 3, "сценаристът пише клипа")
            script = await write_script(self.rt.montage.llm, options["writer_model"], package, analysis, shots,
                                        options["notes"], singer=self._singer_brief(singer))
            data["script"] = script
            data["shots"] = [s.to_dict() for s in shots]
            self.save(data)
        script = data["script"]

        # Stills first: cheap, and every moving shot starts from its still.
        for index, shot in enumerate(shots):
            if shot.asset_id:
                continue
            self._progress(data, 8 + int(40 * index / len(shots)), f"кадър {index + 1}/{len(shots)}")
            prompt = full_prompt(shot, script if singer else {k: v for k, v in script.items() if k != "singer"})
            if shot.note:
                prompt = f"{shot.note.strip().rstrip('.')}. {prompt}"
            negative = f"{NEGATIVE_STILL}, captions, subtitles, signage, writing"
            if not (shot.sing and singer):  # the singer's own face must stay the same in every singing shot
                negative += ", identical faces, same outfit, clones"
            payload = {"provider": options["image_provider"], "model": options["image_model"],
                       "prompt": prompt, "negative_prompt": negative,
                       "negative_prompt_optional": True, "n": 2 if shot.pick else 1, "aspect_ratio": options["aspect"],
                       "project": f"clip-{data['name']}"}
            if shot.sing and singer:
                payload["character_id"] = singer.id  # description + reference portraits from the library
            _req, _model, cost = await images.prepare(payload)
            left = self._budget_left(data)
            if left is not None and cost.amount_usd and cost.amount_usd > left + 1e-9:
                shot.error = "бюджетът свърши; ползва предишната картина"
                shot.asset_id = shots[index - 1].asset_id if index else None
                continue
            result = None
            for attempt in range(2):
                try:
                    result = await images.generate(payload)
                    break
                except ProviderError as exc:
                    shot.error = (getattr(exc, "message", None) or str(exc))[:300]
                    payload["prompt"] = f"{shot.camera or 'medium'} shot, {script.get('look') or ''}, atmospheric scene, no people"
                    payload.pop("character_id", None)  # the fallback picture has no people
            if result and result.get("assets"):
                shot.asset_id = result["assets"][0]["id"]
                shot.alternatives = [a["id"] for a in result["assets"]] if len(result["assets"]) > 1 else []
                shot.error = None
                data["spent_usd"] = round(float(data.get("spent_usd") or 0) + float(result.get("actual_cost") or cost.amount_usd or 0), 5)
            elif index:
                shot.asset_id = shots[index - 1].asset_id  # a refused picture reuses its neighbour
            data["shots"] = [s.to_dict() for s in shots]
            self.save(data)
        if not any(s.asset_id for s in shots):
            raise ValidationFailed("No still could be generated.")
        for index, shot in enumerate(shots):  # the first shot may still lack a picture
            if not shot.asset_id:
                shot.asset_id = next(s.asset_id for s in shots if s.asset_id)

        # Moving shots: submit all, then wait. Hosts that refused a task are skipped for the rest of the run.
        dead: set[str] = set()
        moving = [s for s in shots if s.motion == "video" and not s.video_path]
        for index, shot in enumerate(moving):
            if shot.video_job_id:
                continue
            self._progress(data, 50 + int(10 * index / max(1, len(moving))), f"изпращам видео {index + 1}/{len(moving)}")
            await self._submit_shot(data, shot, script, jobs, dead)
            data["shots"] = [s.to_dict() for s in shots]
            self.save(data)
        waiting = [s for s in shots if s.video_job_id and not s.video_path]
        for index, shot in enumerate(waiting):
            self._progress(data, 60 + int(20 * index / max(1, len(waiting))), f"чакам видео {index + 1}/{len(waiting)}")
            while shot.video_job_id:
                job = await self.rt.worker.wait_for(shot.video_job_id)
                if job and job.status == "completed" and job.output_path and Path(job.output_path).is_file():
                    shot.video_path = job.output_path
                    if job.actual_cost is not None and job.estimated_cost is not None:
                        data["spent_usd"] = round(float(data["spent_usd"]) - float(job.estimated_cost) + float(job.actual_cost), 5)
                    break
                failure = f"{getattr(job, 'provider', '?')}: {getattr(job, 'status', 'missing')}: {getattr(job, 'error_message', '')}"[:300]
                shot.video_job_id = None
                if job and not job.remote_job_id:
                    # The host refused before accepting the task (empty balance, bad key...): nothing
                    # was billed, so give the money back and send the shot to the backup host.
                    data["spent_usd"] = round(max(0.0, float(data["spent_usd"]) - float(job.estimated_cost or 0)), 5)
                    dead.add(job.provider)
                    if await self._submit_shot(data, shot, script, jobs, dead, failure=failure):
                        self.save(data)
                        continue
                shot.motion, shot.error = "still", shot.error or failure
            data["shots"] = [s.to_dict() for s in shots]
            self.save(data)

        await self._lipsync(data, shots, package)
        parallax = await self._parallax(data, shots)

        # Render.
        sources: dict[str, tuple[Path, bool]] = {}
        for shot in shots:
            if shot.lipsync_path and Path(shot.lipsync_path).is_file():
                sources[shot.id] = (Path(shot.lipsync_path), True)
            elif shot.motion == "video" and shot.video_path:
                sources[shot.id] = (Path(shot.video_path), True)
            elif shot.id in parallax:
                sources[shot.id] = (parallax[shot.id], True)
            else:
                sources[shot.id] = (Path(gallery.get(shot.asset_id).path), False)
        folder = self.root / data["name"]
        out_dir = Path(self.rt.settings.current.output_dir or (self.rt.paths.output_dir)) / "musicvideo"
        dest = out_dir / clip_file_name(data)
        self._progress(data, 82, "монтаж")
        result = await asyncio.to_thread(
            render_clip, self.rt.ffmpeg, shots=shots, sources=sources, audio=package.audio, analysis=analysis,
            work_dir=folder / "work", dest=dest, aspect=options["aspect"], hd=options["hd"],
            lyrics_on_screen=options["lyrics_on_screen"],
            progress=lambda pct, stage: self._progress(data, 82 + int(pct * 0.17), stage),
        )
        data["outputs"] = {"video": result["path"], "render": result}
        data["sync_report"] = sync_report(shots, analysis)
        data["shots"] = [s.to_dict() for s in shots]
        try:
            self.rt.gallery.ingest_path(Path(result["path"]), kind="video", mime="video/mp4",
                                        title=f"Клип: {data['title']}", prompt=script.get("concept") or "",
                                        model="musicvideo", provider="local", tags=["musicvideo"], source="musicvideo")
        except Exception:
            pass
        for leftover in (folder / "work").glob("seg_*.mp4"):
            leftover.unlink(missing_ok=True)

    # ------------------------------------------------------------ lyrics clip
    async def _run_lyrics(self, data: dict[str, Any], package: Any, analysis: SongAnalysis, shots: list[Shot]) -> None:
        """Writer -> one picture per look -> one Vork scene (pictures, slow moves, sung words) -> song, grain, grade."""
        from app.musicvideo.lyrics_clip import NEGATIVE, build_lyric_scene, finish_command, read_space, write_lyric_looks
        from app.musicvideo.render import FPS, SIZES, SIZES_HD
        from app.vork_engine import Vork, find_fonts

        options = data["options"]
        images, gallery = self.rt.image_service, self.rt.gallery
        if not data.get("script"):
            self._progress(data, 3, "сценаристът избира картините")
            data["script"] = await write_lyric_looks(self.rt.montage.llm, options["writer_model"], package, analysis,
                                                     shots, options["notes"])
            data["shots"] = [s.to_dict() for s in shots]
            self.save(data)

        looks = sorted({s.look for s in shots if s.look is not None})
        done = {s.look: s.asset_id for s in shots if s.asset_id}
        for n, look in enumerate(looks):
            if done.get(look):
                continue
            first = next(s for s in shots if s.look == look)
            self._progress(data, 8 + int(50 * n / max(1, len(looks))), f"картина {n + 1}/{len(looks)}")
            prompt = first.prompt
            if first.note:
                prompt = f"{first.note.strip().rstrip('.')}. {prompt}"
            payload = {"provider": options["image_provider"], "model": options["image_model"], "prompt": prompt,
                       "negative_prompt": NEGATIVE, "negative_prompt_optional": True, "n": 1,
                       "aspect_ratio": options["aspect"], "project": f"clip-{data['name']}"}
            _req, _model, cost = await images.prepare(payload)
            left = self._budget_left(data)
            if left is not None and cost.amount_usd and cost.amount_usd > left + 1e-9:
                first.error = "бюджетът свърши; ползва друга картина"
                continue
            try:
                result = await images.generate(payload)
            except ProviderError as exc:
                first.error = (getattr(exc, "message", None) or str(exc))[:300]
                continue
            if result and result.get("assets"):
                done[look] = result["assets"][0]["id"]
                data["spent_usd"] = round(float(data.get("spent_usd") or 0)
                                          + float(result.get("actual_cost") or cost.amount_usd or 0), 5)
            for shot in shots:
                if shot.look in done:
                    shot.asset_id = done[shot.look]
            data["shots"] = [s.to_dict() for s in shots]
            self.save(data)
        if not done:
            raise ValidationFailed("No picture could be generated.")
        spare = list(done.values())
        for k, shot in enumerate(shots):  # a look whose picture failed borrows another one
            shot.asset_id = done.get(shot.look) or spare[k % len(spare)]

        width, height = (SIZES_HD if options.get("hd") else SIZES).get(options["aspect"], SIZES["16:9"])
        folder = self.root / data["name"] / "vork"
        folder.mkdir(parents=True, exist_ok=True)
        pictures: dict[int, str] = {}
        by_asset: dict[str, str] = {}
        for shot in shots:
            if shot.look is None or shot.look in pictures:
                continue
            if shot.asset_id not in by_asset:
                source = Path(gallery.get(shot.asset_id).path)
                target = folder / f"look{shot.look}{source.suffix.lower() or '.png'}"
                target.write_bytes(source.read_bytes())
                by_asset[shot.asset_id] = target.name
            pictures[shot.look] = by_asset[shot.asset_id]
        # The words go where the picture really is empty (the model does not always obey the prompt),
        # dark on a light background, light on a dark one.
        inks: dict[int, str] = {}
        portrait = height > width
        for look, file in pictures.items():
            planned = next((s.space for s in shots if s.look == look), "")
            try:
                space, inks[look] = read_space(str(folder / file), portrait=portrait, planned=planned)
            except Exception:  # an unreadable picture keeps its planned side
                continue
            for shot in shots:
                if shot.look == look:
                    shot.space = space
        fonts = find_fonts()
        if fonts is None:
            raise ValidationFailed("Няма шрифт с кирилица за Vork (ATELIER_CARD_FONT_BOLD).")
        scene = build_lyric_scene(shots, analysis, pictures, width=width, height=height, fps=FPS, font=str(fonts[1]), inks=inks,
                                  lyrics=bool(options.get("lyrics_on_screen")))
        scene_path = folder / "scene.json"
        scene_path.write_text(json.dumps(scene, ensure_ascii=False, indent=1), encoding="utf-8")
        self._progress(data, 62, "Vork рисува клипа")
        vork = self.vork or Vork()
        raw = await asyncio.to_thread(vork.render, scene_path, folder / "picture.mp4",
                                      timeout=max(900.0, analysis.duration * 30))
        out_dir = Path(self.rt.settings.current.output_dir or (self.rt.paths.output_dir)) / "musicvideo"
        out_dir.mkdir(parents=True, exist_ok=True)
        dest = out_dir / clip_file_name(data)
        self._progress(data, 92, "звук, зърно и цвят")
        command = finish_command(self.rt.ffmpeg.binary, str(raw), str(package.audio), str(dest), duration=analysis.duration)
        proc = await asyncio.to_thread(subprocess.run, command, capture_output=True, text=True, encoding="utf-8",
                                       errors="replace", timeout=max(600, int(analysis.duration * 10)))
        if proc.returncode != 0 or not dest.is_file():
            raise AtelierError(f"FFmpeg could not finish the lyrics clip: {(proc.stderr or '')[-400:]}")
        data["outputs"] = {"video": str(dest), "render": {"path": str(dest), "engine": "vork", "width": width,
                                                           "height": height, "fps": FPS, "pictures": len(set(pictures.values()))}}
        data["sync_report"] = sync_report(shots, analysis)
        data["shots"] = [s.to_dict() for s in shots]
        try:
            gallery.ingest_path(dest, kind="video", mime="video/mp4", title=f"Lyrics clip: {data['title']}",
                                prompt=(data.get("script") or {}).get("concept") or "", model="musicvideo-lyrics",
                                provider="local", tags=["musicvideo", "lyrics"], source="musicvideo")
        except Exception:
            pass
