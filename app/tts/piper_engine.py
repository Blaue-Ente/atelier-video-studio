from __future__ import annotations

import os
from pathlib import Path

from app.tts.base import TTSResult
from app.tts.common import engine_public_info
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
        name = Path(model).stem if model else "set PIPER_VOICE to an .onnx voice"
        return [{"id": model or "default", "name": name}]

    def install_hint(self) -> dict[str, str]:
        pip = "python -m pip install piper-tts"
        voice = "then download an English voice .onnx + .json (e.g. en_US-lessac-medium) and set PIPER_VOICE=/path/to/en_US-lessac-medium.onnx"
        return {
            "linux": f"{pip} && {voice}",
            "windows": f"{pip} && {voice}",
            "macos": f"{pip} && {voice}",
        }

    def public_info(self) -> dict:
        model = os.environ.get("PIPER_VOICE", "").strip()
        return engine_public_info(
            self,
            kind="local_tts",
            extra={"voice_model": bool(model), "voice_model_set": bool(model)},
        )

    def synthesize(self, text: str, *, voice: str | None, dest: Path) -> TTSResult:
        if not self.installed():
            raise RuntimeError("Piper is not installed. " + self.install_hint()["linux"])
        from piper import PiperVoice  # type: ignore

        model = (voice or os.environ.get("PIPER_VOICE") or "").strip()
        if not model:
            raise RuntimeError("Set PIPER_VOICE to a Piper .onnx voice model path.")
        piper_voice = PiperVoice.load(model)
        dest.parent.mkdir(parents=True, exist_ok=True)
        import wave

        with wave.open(str(dest), "wb") as handle:
            piper_voice.synthesize(text, handle)
        duration = wav_duration(dest)
        return TTSResult(
            path=dest,
            duration=duration,
            timestamps=estimate_word_times(text, duration),
            extra={"engine": self.id, "voice": model},
        )
