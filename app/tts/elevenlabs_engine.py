from __future__ import annotations

import base64
from pathlib import Path

import httpx

from app.errors import MissingApiKey
from app.secrets import SecretStore
from app.tts.base import TTSResult
from app.tts.common import engine_public_info
from app.tts.timestamps import estimate_word_times, timestamps_from_alignment
from app.wavutil import wav_duration

DEFAULT_VOICES = [
    {"id": "JBFqnCBsd6RMkjVDRZzb", "name": "George"},
    {"id": "21m00Tcm4TlvDq8ikWAM", "name": "Rachel"},
    {"id": "pNInz6obpgDQGcFmaJgB", "name": "Adam"},
]
API = "https://api.elevenlabs.io/v1"


class ElevenLabsEngine:
    id = "elevenlabs"
    display_name = "ElevenLabs"
    docs_url = "https://elevenlabs.io/docs/api-reference/text-to-speech"
    unverified = False

    def __init__(self, secrets: SecretStore | None = None) -> None:
        self.secrets = secrets

    def installed(self) -> bool:
        return True

    def has_key(self) -> bool:
        return bool(self.secrets and self.secrets.get(self.id))

    def voices(self) -> list[dict[str, str]]:
        return list(DEFAULT_VOICES)

    def install_hint(self) -> dict[str, str]:
        msg = "No local package. Add an ElevenLabs API key in Settings (provider id: elevenlabs) or ELEVENLABS_API_KEY in .env."
        return {"linux": msg, "windows": msg, "macos": msg}

    def public_info(self) -> dict:
        return engine_public_info(self, kind="cloud_tts", extra={"needs_key": True})

    def synthesize(self, text: str, *, voice: str | None, dest: Path) -> TTSResult:
        if not self.secrets:
            raise MissingApiKey(self.id)
        key = self.secrets.get(self.id)
        if not key:
            raise MissingApiKey(self.id)
        voice_id = (voice or DEFAULT_VOICES[0]["id"]).strip()
        dest.parent.mkdir(parents=True, exist_ok=True)
        headers = {
            "xi-api-key": key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload = {"text": text, "model_id": "eleven_multilingual_v2"}
        url = f"{API}/text-to-speech/{voice_id}/with-timestamps"
        with httpx.Client(timeout=120.0) as client:
            response = client.post(url, headers=headers, json=payload)
            if response.status_code >= 400:
                # Fall back to the plain TTS endpoint (audio only).
                audio = client.post(
                    f"{API}/text-to-speech/{voice_id}",
                    headers={**headers, "Accept": "audio/mpeg"},
                    json=payload,
                )
                audio.raise_for_status()
                dest = dest.with_suffix(".mp3")
                dest.write_bytes(audio.content)
                duration = max(0.8, len(text.split()) / 2.7)
                return TTSResult(
                    path=dest,
                    duration=duration,
                    timestamps=estimate_word_times(text, duration),
                    extra={"engine": self.id, "voice": voice_id},
                )
            body = response.json()
        audio_b64 = body.get("audio_base64") or body.get("audio")
        if not audio_b64:
            raise RuntimeError("ElevenLabs response had no audio.")
        dest.write_bytes(base64.b64decode(audio_b64))
        duration = wav_duration(dest) if dest.suffix.lower() == ".wav" else max(0.8, len(text.split()) / 2.7)
        stamps = timestamps_from_alignment(body.get("alignment") or {}, duration) or estimate_word_times(text, duration)
        return TTSResult(
            path=dest,
            duration=duration,
            timestamps=stamps,
            extra={"engine": self.id, "voice": voice_id},
        )
