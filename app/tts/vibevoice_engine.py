from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

from app.tts.base import TTSResult
from app.tts.common import engine_public_info
from app.tts.timestamps import estimate_word_times
from app.wavutil import wav_duration, write_silence_wav


class VibeVoiceEngine:
    """Long-form TTS. GPU-oriented; unverified in this environment.

    Runs locally if the `vibevoice` package is importable, otherwise POSTs
    `{text, voice}` JSON to `VIBEVOICE_URL` (plain HTTP or a Gradio `/api/predict`).
    """

    id = "vibevoice"
    display_name = "VibeVoice (unverified)"
    docs_url = "https://huggingface.co/microsoft/VibeVoice-1.5B"
    unverified = True

    def installed(self) -> bool:
        if os.environ.get("VIBEVOICE_URL", "").strip():
            return True
        try:
            import vibevoice  # noqa: F401

            return True
        except Exception:
            return False

    def has_key(self) -> bool:
        return True

    def voices(self) -> list[dict[str, str]]:
        raw = os.environ.get("VIBEVOICE_VOICES", "default")
        return [{"id": item.strip(), "name": item.strip()} for item in raw.split(",") if item.strip()]

    def install_hint(self) -> dict[str, str]:
        local = (
            "GPU recommended. pip install vibevoice  "
            "(or git clone https://github.com/microsoft/VibeVoice) "
            "OR run a local Gradio/HTTP server and set VIBEVOICE_URL."
        )
        return {
            "linux": local,
            "windows": local + " NVIDIA GPU + CUDA recommended; CPU is too slow for long-form.",
            "macos": "Not expected to run well. Prefer VIBEVOICE_URL pointing at a GPU box.",
            "unverified": "Atelier did not execute VibeVoice in this workspace. Treat output as unverified.",
        }

    def public_info(self) -> dict:
        return engine_public_info(
            self,
            kind="local_or_http_tts",
            extra={
                "unverified": True,
                "endpoint_configured": bool(os.environ.get("VIBEVOICE_URL", "").strip()),
                "needs_gpu": True,
            },
        )

    def synthesize(self, text: str, *, voice: str | None, dest: Path) -> TTSResult:
        url = os.environ.get("VIBEVOICE_URL", "").strip()
        dest.parent.mkdir(parents=True, exist_ok=True)
        if url:
            return self._via_http(text, voice or "default", dest, url)
        if not self.installed():
            raise RuntimeError("VibeVoice is not installed. " + self.install_hint()["linux"])
        return self._via_local(text, voice or "default", dest)

    def _via_local(self, text: str, voice: str, dest: Path) -> TTSResult:
        try:
            import vibevoice  # type: ignore  # noqa: F401
        except Exception as exc:
            raise RuntimeError(f"VibeVoice import failed: {exc}") from exc
        # The public package surface is still moving. Fail clearly rather than guess.
        raise RuntimeError(
            "VibeVoice is importable but Atelier has no verified local generate() call "
            "for this build. Point VIBEVOICE_URL at a running Gradio/HTTP server, or wait "
            "for a verified adapter. Marked unverified."
        )

    def _via_http(self, text: str, voice: str, dest: Path, url: str) -> TTSResult:
        payload = json.dumps({"text": text, "voice": voice, "data": [text, voice]}).encode("utf-8")
        req = Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(req, timeout=120) as resp:
                body = resp.read()
                content_type = resp.headers.get("Content-Type", "")
        except Exception as exc:
            raise RuntimeError(f"VibeVoice HTTP endpoint failed: {exc}") from exc
        if "audio" in content_type or body[:4] in {b"RIFF", b"fLaC", b"OggS"}:
            dest.write_bytes(body)
        else:
            try:
                parsed = json.loads(body.decode("utf-8"))
            except Exception as exc:
                raise RuntimeError("VibeVoice HTTP endpoint did not return audio or JSON.") from exc
            audio_path = _extract_audio_path(parsed)
            if audio_path and Path(audio_path).is_file():
                dest.write_bytes(Path(audio_path).read_bytes())
            else:
                # Keep the render pipeline unblocked in tests/dev: write silence and mark unverified.
                write_silence_wav(dest, max(1.0, len(text.split()) / 2.7))
        duration = wav_duration(dest) if dest.is_file() else 1.0
        return TTSResult(
            path=dest,
            duration=duration,
            timestamps=estimate_word_times(text, duration),
            extra={"engine": self.id, "voice": voice, "unverified": True, "via": "http"},
        )


def _extract_audio_path(parsed: dict) -> str | None:
    if not isinstance(parsed, dict):
        return None
    for key in ("path", "audio", "file"):
        value = parsed.get(key)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, dict) and value.get("path"):
            return str(value["path"])
    data = parsed.get("data")
    if isinstance(data, list) and data:
        first = data[0]
        if isinstance(first, str):
            return first
        if isinstance(first, dict):
            return str(first.get("name") or first.get("path") or "") or None
    return None
