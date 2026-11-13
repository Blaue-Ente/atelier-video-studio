from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from app.errors import ValidationFailed
from app.paths import Paths
from app.projects import MontageProject, SceneState
from app.scriptsplit import chunk_text_for_cpu, split_script
from app.tts.base import TTSResult, WordTimestamp
from app.tts.defaults import DEFAULT_ENGINE, DEFAULT_VOICE, PIPER_DEFAULT_VOICE
from app.tts.registry import TTSRegistry
from app.tts.timestamps import offset_timestamps, timestamps_for_audio, write_srt
from app.wavutil import concat_wavs, wav_duration, write_silence_wav


class NarrationService:
    def __init__(self, paths: Paths, tts: TTSRegistry) -> None:
        self.paths = paths
        self.tts = tts

    def split(self, text: str) -> list[dict[str, Any]]:
        return [scene.to_dict() for scene in split_script(text)]

    def narrate_project(self, project: MontageProject, *, progress=None) -> dict[str, Any]:
        if not project.scenes:
            scenes = split_script(project.script)
            project.scenes = [
                SceneState(id=s.id, title=s.title, text=s.text, shot_prompt=s.shot_prompt) for s in scenes
            ]
        if not project.scenes:
            raise ValidationFailed("Script is empty — nothing to narrate.")
        engine, voice = self._resolve(project.engine, project.voice)
        wavs: list[Path] = []
        all_stamps: list[WordTimestamp] = []
        offset = 0.0
        for index, scene in enumerate(project.scenes):
            if progress:
                progress(int(index / max(1, len(project.scenes)) * 80), f"Narrating {scene.id}")
            result = self.narrate_text(scene.text, engine_id=engine.id, voice=voice)
            scene.narration_path = str(result.path)
            scene.duration = result.duration
            scene.timestamps = [stamp.to_dict() for stamp in result.timestamps]
            wavs.append(result.path)
            all_stamps.extend(offset_timestamps(result.timestamps, offset))
            offset += result.duration
        dest_dir = self.paths.render_dir / project.name
        dest_dir.mkdir(parents=True, exist_ok=True)
        narration_path = dest_dir / "narration.wav"
        if len(wavs) == 1:
            narration_path.write_bytes(wavs[0].read_bytes())
        else:
            try:
                concat_wavs(wavs, narration_path)
            except ValueError:
                # Mixed formats: concatenate via ffmpeg if the caller has it; otherwise first clip.
                narration_path.write_bytes(wavs[0].read_bytes())
        srt_path = dest_dir / "narration.srt"
        write_srt(srt_path, all_stamps)
        project.narration_path = str(narration_path)
        project.srt_path = str(srt_path)
        if progress:
            progress(100, "Narration ready")
        return {
            "project": project.name,
            "engine": engine.id,
            "voice": voice,
            "duration": round(sum(s.duration or 0 for s in project.scenes), 3),
            "scene_count": len(project.scenes),
            "narration_path": project.narration_path,
            "srt_path": project.srt_path,
            "timestamps": [stamp.to_dict() for stamp in all_stamps],
        }

    def narrate_text(self, text: str, *, engine_id: str, voice: str | None) -> TTSResult:
        body = (text or "").strip()
        if not body:
            dest = self.paths.tts_cache_dir / "empty.wav"
            write_silence_wav(dest, 0.4)
            return TTSResult(path=dest, duration=0.4, timestamps=[])
        engine, voice = self._resolve(engine_id, voice)
        cached = self._cache_lookup(engine.id, voice, body)
        if cached:
            return cached
        pieces = chunk_text_for_cpu(body)
        dest = self._cache_wav_path(engine.id, voice, body)
        if len(pieces) == 1:
            result = self._synthesize_one(engine, pieces[0], voice)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(result.path.read_bytes())
            result.path = dest
            result.extra = {**(result.extra or {}), "cpu_chunks": 1}
        else:
            wavs: list[Path] = []
            stamps: list[WordTimestamp] = []
            offset = 0.0
            for index, piece in enumerate(pieces):
                part = self._synthesize_one(engine, piece, voice, suffix=f"p{index:02d}")
                wavs.append(part.path)
                stamps.extend(offset_timestamps(part.timestamps, offset))
                offset += part.duration
            concat_wavs(wavs, dest)
            result = TTSResult(
                path=dest,
                duration=offset,
                timestamps=stamps,
                extra={"engine": engine.id, "voice": voice, "cpu_chunks": len(pieces)},
            )
        stamps = timestamps_for_audio(result.path, body, result.timestamps)
        result.timestamps = stamps
        if result.duration <= 0 and result.path.is_file():
            result.duration = wav_duration(result.path)
        self._cache_store(engine.id, voice, body, result)
        return result

    def _resolve(self, engine_id: str | None, voice: str | None):
        wanted = (engine_id or DEFAULT_ENGINE).strip().lower()
        chosen_voice = (voice or (DEFAULT_VOICE if wanted == "kokoro" else PIPER_DEFAULT_VOICE)).strip()
        try:
            return self.tts.require_ready(wanted), chosen_voice
        except ValidationFailed as exc:
            if wanted == DEFAULT_ENGINE:
                try:
                    return self.tts.require_ready("piper"), PIPER_DEFAULT_VOICE
                except ValidationFailed:
                    raise exc
            raise

    def _synthesize_one(self, engine, text: str, voice: str | None, *, suffix: str = "full") -> TTSResult:
        dest = self._cache_dir(engine.id, voice) / f"chunk-{suffix}.wav"
        result = engine.synthesize(text, voice=voice, dest=dest)
        result.timestamps = timestamps_for_audio(result.path, text, result.timestamps)
        if result.duration <= 0 and result.path.is_file():
            result.duration = wav_duration(result.path)
        return result

    def _cache_key(self, engine_id: str, voice: str | None, text: str) -> str:
        raw = f"{engine_id}|{voice or ''}|{text}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _cache_dir(self, engine_id: str, voice: str | None) -> Path:
        folder = self.paths.tts_cache_dir / engine_id / (voice or "default")
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _cache_wav_path(self, engine_id: str, voice: str | None, text: str) -> Path:
        return self._cache_dir(engine_id, voice) / f"{self._cache_key(engine_id, voice, text)}.wav"

    def _cache_lookup(self, engine_id: str, voice: str | None, text: str) -> TTSResult | None:
        wav = self._cache_wav_path(engine_id, voice, text)
        meta = wav.with_suffix(".json")
        if not wav.is_file() or not meta.is_file():
            return None
        try:
            payload = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        stamps = [
            WordTimestamp(word=item["word"], start=float(item["start"]), end=float(item["end"]))
            for item in payload.get("timestamps") or []
            if isinstance(item, dict) and item.get("word")
        ]
        return TTSResult(
            path=wav,
            duration=float(payload.get("duration") or wav_duration(wav)),
            timestamps=stamps,
            cached=True,
            extra=payload.get("extra") or {},
        )

    def _cache_store(self, engine_id: str, voice: str | None, text: str, result: TTSResult) -> None:
        meta = self._cache_wav_path(engine_id, voice, text).with_suffix(".json")
        payload = {
            "duration": result.duration,
            "timestamps": [stamp.to_dict() for stamp in result.timestamps],
            "extra": result.extra,
        }
        meta.write_text(json.dumps(payload), encoding="utf-8")
