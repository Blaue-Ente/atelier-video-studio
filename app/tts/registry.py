from __future__ import annotations

from app.errors import ValidationFailed
from app.secrets import SecretStore
from app.tts.base import TTSEngine
from app.tts.elevenlabs_engine import ElevenLabsEngine
from app.tts.kokoro_engine import KokoroEngine
from app.tts.piper_engine import PiperEngine
from app.tts.vibevoice_engine import VibeVoiceEngine


class TTSRegistry:
    def __init__(self, secrets: SecretStore, extra: list[TTSEngine] | None = None) -> None:
        builtins: list[TTSEngine] = [
            KokoroEngine(),
            PiperEngine(),
            VibeVoiceEngine(),
            ElevenLabsEngine(secrets),
        ]
        by_id = {engine.id: engine for engine in builtins}
        for engine in extra or []:
            by_id[engine.id] = engine
        self._engines = list(by_id.values())

    def ids(self) -> list[str]:
        return [engine.id for engine in self._engines]

    def get(self, engine_id: str) -> TTSEngine:
        wanted = (engine_id or "kokoro").strip().lower()
        for engine in self._engines:
            if engine.id == wanted:
                return engine
        raise ValidationFailed(f"Unknown TTS engine '{engine_id}'.", supported={"engines": self.ids()})

    def list_public(self) -> list[dict]:
        return [engine.public_info() for engine in self._engines]

    def require_ready(self, engine_id: str) -> TTSEngine:
        engine = self.get(engine_id)
        info = engine.public_info()
        if not info.get("installed"):
            hint = engine.install_hint()
            raise ValidationFailed(
                f"TTS engine '{engine.id}' is not installed. {hint.get('linux') or ''}",
                supported={"install_hint": hint, "engine": info},
            )
        if not engine.has_key():
            raise ValidationFailed(
                f"TTS engine '{engine.id}' needs an API key. Add it in Settings (never pasted into logs).",
                supported={"engine": info},
            )
        return engine
