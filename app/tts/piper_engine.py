from __future__ import annotations

import os
from pathlib import Path

from app.errors import ValidationFailed
from app.tts.base import TTSResult
from app.tts.common import engine_public_info
from app.tts.defaults import PIPER_DEFAULT_VOICE, piper_voice_blocked
from app.tts.timestamps import estimate_word_times
from app.wavutil import wav_duration


class PiperEngine:
    id = "piper"
    display_name = "Piper"
    docs_url = "https://github.com/rhasspy/piper"
    unverified = False

    def installed(self) -> bool:
        try:
            import piper  # noqa: F401

            return True
        except Exception:
            return False

    def has_key(self) -> bool:
        return True

    def voices(self) -> list[dict[str, str]]:
        model = os.environ.get("PIPER_VOICE", "").strip()
        if piper_voice_blocked(model):
            model = ""
        listed = [
            {
                "id": model or PIPER_DEFAULT_VOICE,
                "name": f"{PIPER_DEFAULT_VOICE} (public domain fallback)",
            }
        ]
        return listed

    def install_hint(self) -> dict[str, str]:
        pip = "python -m pip install piper-tts"
        voice = (
            f"download the public-domain {PIPER_DEFAULT_VOICE}.onnx + .json "
            f"and set PIPER_VOICE to that path. Do not use en_US-ryan (CC BY-NC-SA)."
        )
        return {
            "linux": f"{pip} && {voice}",
            "windows": f"{pip} && {voice}",
            "macos": f"{pip} && {voice}",
        }

    def public_info(self) -> dict:
        model = os.environ.get("PIPER_VOICE", "").strip()
        if piper_voice_blocked(model):
            model = ""
        return engine_public_info(
            self,
            kind="local_tts",
            extra={
                "fallback": True,
                "default_voice": PIPER_DEFAULT_VOICE,
                "license": "public domain (en_US-bryce-medium)",
                "blocked_voices": ["en_US-ryan"],
                "voice_model_set": bool(model),
            },
        )

    def synthesize(self, text: str, *, voice: str | None, dest: Path) -> TTSResult:
        model = (voice or os.environ.get("PIPER_VOICE") or PIPER_DEFAULT_VOICE).strip()
        if piper_voice_blocked(model):
            raise ValidationFailed(
                "Piper voice en_US-ryan is CC BY-NC-SA and is not bundled or allowed as a default. "
                f"Use public-domain {PIPER_DEFAULT_VOICE} instead."
            )
        if not self.installed():
            raise RuntimeError("Piper is not installed. " + self.install_hint()["linux"])
        from piper import PiperVoice  # type: ignore

        path = Path(model).expanduser()
        if not path.is_file() and not model.endswith(".onnx"):
            raise RuntimeError(
                f"Set PIPER_VOICE to the {PIPER_DEFAULT_VOICE}.onnx voice model path. Got: {model}"
            )
        piper_voice = PiperVoice.load(str(path) if path.is_file() else model)
        dest.parent.mkdir(parents=True, exist_ok=True)
        import wave

        with wave.open(str(dest), "wb") as handle:
            piper_voice.synthesize(text, handle)
        duration = wav_duration(dest)
        return TTSResult(
            path=dest,
            duration=duration,
            timestamps=estimate_word_times(text, duration),
            extra={"engine": self.id, "voice": Path(model).stem},
        )
