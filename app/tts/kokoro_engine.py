from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from app.tts.base import TTSResult, WordTimestamp
from app.tts.common import engine_public_info
from app.tts.defaults import DEFAULT_SPEED, DEFAULT_VOICE, KOKORO_FALLBACK_VOICE
from app.tts.kokoro_tokens import timestamps_from_kokoro_results
from app.tts.timestamps import align_with_whisper, estimate_word_times, timestamps_from_alignment
from app.wavutil import write_float_wav, wav_duration

_PIPELINES: dict[str, Any] = {}
_PIPELINE_LOCK = threading.Lock()


def pipeline_cache_key(voice: str) -> str:
    lang = "b" if (voice or "").startswith("b") else "a"
    return f"{lang}:{voice}"


def create_kokoro_pipeline(voice: str):
    """Build a KPipeline. Isolated so tests can stub construction."""
    from kokoro import KPipeline  # type: ignore

    lang = "b" if (voice or "").startswith("b") else "a"
    return KPipeline(lang_code=lang)


def get_kokoro_pipeline(voice: str):
    key = pipeline_cache_key(voice)
    with _PIPELINE_LOCK:
        pipe = _PIPELINES.get(key)
        if pipe is None:
            pipe = create_kokoro_pipeline(voice)
            _PIPELINES[key] = pipe
        return pipe


KOKORO_VOICES = [
    {"id": "am_fenrir", "name": "Fenrir (US, default)", "default": True},
    {"id": "bm_george", "name": "George (UK, fallback)", "fallback": True},
    {"id": "am_michael", "name": "Michael (US)"},
    {"id": "am_adam", "name": "Adam (US)"},
    {"id": "af_heart", "name": "Heart (US)"},
    {"id": "af_bella", "name": "Bella (US)"},
    {"id": "bm_lewis", "name": "Lewis (UK)"},
    {"id": "bf_emma", "name": "Emma (UK)"},
    {"id": "bf_isabella", "name": "Isabella (UK)"},
]


class KokoroEngine:
    id = "kokoro"
    display_name = "Kokoro-82M (CPU)"
    docs_url = "https://huggingface.co/hexgrad/Kokoro-82M"
    unverified = False

    def installed(self) -> bool:
        try:
            import kokoro  # noqa: F401

            return True
        except Exception:
            return False

    def has_key(self) -> bool:
        return True

    def voices(self) -> list[dict[str, str]]:
        return list(KOKORO_VOICES)

    def install_hint(self) -> dict[str, str]:
        pip = "python -m pip install kokoro soundfile espeakng-loader"
        return {
            "linux": f"sudo apt install espeak-ng && {pip}   # CPU; default voice am_fenrir at speed 1.0",
            "windows": (
                "Install eSpeak NG from https://github.com/espeak-ng/espeak-ng/releases "
                f"(or choco install espeak), then {pip}   # in the Atelier venv"
            ),
            "macos": f"brew install espeak-ng && {pip}",
        }

    def public_info(self) -> dict:
        return engine_public_info(
            self,
            kind="local_tts",
            extra={
                "default": True,
                "cpu": True,
                "default_voice": DEFAULT_VOICE,
                "fallback_voice": KOKORO_FALLBACK_VOICE,
                "speed": DEFAULT_SPEED,
                "language": "en",
            },
        )

    def synthesize(self, text: str, *, voice: str | None, dest: Path) -> TTSResult:
        if not self.installed():
            raise RuntimeError("Kokoro is not installed. " + self.install_hint()["linux"])
        chosen = (voice or DEFAULT_VOICE).strip()
        candidates = [chosen]
        if chosen != KOKORO_FALLBACK_VOICE:
            candidates.append(KOKORO_FALLBACK_VOICE)
        last_error: Exception | None = None
        for candidate in candidates:
            try:
                return self._run(text, candidate, dest)
            except Exception as exc:
                last_error = exc
        raise RuntimeError(
            f"Kokoro failed for {candidates} (default {DEFAULT_VOICE}, fallback {KOKORO_FALLBACK_VOICE}): {last_error}"
        )

    def _run(self, text: str, voice: str, dest: Path) -> TTSResult:
        pipeline = get_kokoro_pipeline(voice)
        chunks: list = []
        rate = 24000
        try:
            generator = pipeline(text, voice=voice, speed=DEFAULT_SPEED)
        except TypeError:
            generator = pipeline(text, voice=voice)
        results = list(generator)
        for item in results:
            audio = _audio_from_item(item)
            if audio is None:
                continue
            chunks.append(audio)
            rate = int(getattr(audio, "samplerate", None) or getattr(pipeline, "sample_rate", rate) or 24000)
        if not chunks:
            raise RuntimeError("Kokoro returned no audio.")
        samples = _concat_audio(chunks)
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_float_wav(dest, samples, rate=rate)
        duration = wav_duration(dest)
        stamps = timestamps_from_kokoro_results(results, sample_rate=rate)
        timing = "kokoro_tokens"
        if not stamps:
            whisper = align_with_whisper(dest, text)
            if whisper:
                stamps = whisper
                timing = "whisper"
            else:
                stamps = _maybe_stamps(chunks, text, duration)
                timing = "estimate"
        extra = {
            "engine": self.id,
            "voice": voice,
            "speed": DEFAULT_SPEED,
            "language": "en",
            "timing_source": timing,
        }
        if timing == "estimate":
            extra["timing_warning"] = "Kokoro tokens missing; word times are evenly spread."
        return TTSResult(path=dest, duration=duration, timestamps=stamps, extra=extra)


def _concat_audio(chunks: list):
    try:
        import numpy as np  # type: ignore

        arrays = [np.asarray(chunk, dtype=np.float32).reshape(-1) for chunk in chunks]
        return np.concatenate(arrays)
    except Exception:
        out: list[float] = []
        for chunk in chunks:
            out.extend(float(x) for x in list(chunk))
        return out


def _audio_from_item(item) -> Any:
    if hasattr(item, "audio") and getattr(item, "audio") is not None:
        return item.audio
    if isinstance(item, (tuple, list)) and len(item) >= 3:
        return item[2]
    return None


def _maybe_stamps(chunks: list, text: str, duration: float) -> list[WordTimestamp]:
    for chunk in chunks:
        alignment = getattr(chunk, "alignment", None) or getattr(chunk, "timestamps", None)
        if isinstance(alignment, dict):
            parsed = timestamps_from_alignment(alignment, duration)
            if parsed:
                return parsed
    return estimate_word_times(text, duration)
