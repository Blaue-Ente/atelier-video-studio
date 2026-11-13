from __future__ import annotations

from pathlib import Path

from app.tts.base import TTSResult, WordTimestamp
from app.tts.common import engine_public_info
from app.tts.timestamps import estimate_word_times, timestamps_from_alignment
from app.wavutil import write_float_wav, wav_duration

KOKORO_VOICES = [
    {"id": "am_michael", "name": "Michael (US)"},
    {"id": "am_adam", "name": "Adam (US)"},
    {"id": "af_heart", "name": "Heart (US)"},
    {"id": "af_bella", "name": "Bella (US)"},
    {"id": "bm_george", "name": "George (UK)"},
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
        pip = "python -m pip install 'kokoro>=0.9' soundfile"
        return {
            "linux": f"{pip}   # CPU is enough; first run downloads the 82M weights",
            "windows": f"{pip}   # in the Atelier venv: .venv\\Scripts\\python -m pip install kokoro soundfile",
            "macos": pip,
        }

    def public_info(self) -> dict:
        return engine_public_info(self, kind="local_tts", extra={"default": True, "cpu": True})

    def synthesize(self, text: str, *, voice: str | None, dest: Path) -> TTSResult:
        if not self.installed():
            raise RuntimeError("Kokoro is not installed. " + self.install_hint()["linux"])
        from kokoro import KPipeline  # type: ignore

        chosen = (voice or "am_michael").strip()
        lang = "b" if chosen.startswith("b") else "a"
        pipeline = KPipeline(lang_code=lang)
        chunks: list = []
        rate = 24000
        for _gs, _ps, audio in pipeline(text, voice=chosen):
            chunks.append(audio)
            rate = int(getattr(audio, "samplerate", None) or getattr(pipeline, "sample_rate", rate) or 24000)
        if not chunks:
            raise RuntimeError("Kokoro returned no audio.")
        samples = _concat_audio(chunks)
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_float_wav(dest, samples, rate=rate)
        duration = wav_duration(dest)
        stamps = _maybe_stamps(chunks, text, duration)
        return TTSResult(path=dest, duration=duration, timestamps=stamps, extra={"engine": self.id, "voice": chosen})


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


def _maybe_stamps(chunks: list, text: str, duration: float) -> list[WordTimestamp]:
    for chunk in chunks:
        alignment = getattr(chunk, "alignment", None) or getattr(chunk, "timestamps", None)
        if isinstance(alignment, dict):
            parsed = timestamps_from_alignment(alignment, duration)
            if parsed:
                return parsed
    return estimate_word_times(text, duration)
