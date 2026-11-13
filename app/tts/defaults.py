from __future__ import annotations

from pathlib import Path

DEFAULT_ENGINE = "kokoro"
DEFAULT_VOICE = "am_fenrir"
DEFAULT_SPEED = 1.0
DEFAULT_LANGUAGE = "en"
KOKORO_FALLBACK_VOICE = "bm_george"
PIPER_DEFAULT_VOICE = "en_US-bryce-medium"
CPU_CHUNK_MAX_WORDS = 90
VIBEVOICE_MAX_MINUTES = 10
VIBEVOICE_LICENSE_NOTE = "research-only license, needs GPU, max ~10 min"

# Piper en_US-ryan is CC BY-NC-SA — never bundle it and never use it as a default.
PIPER_BLOCKED_PREFIXES = ("en_us-ryan", "en-us-ryan")


def piper_voice_blocked(name: str | None) -> bool:
    if not name:
        return False
    text = str(name).replace("\\", "/").lower()
    stem = Path(text).stem.replace("_", "-")
    haystack = f"{stem} {text.replace('_', '-')}"
    return any(prefix in haystack for prefix in PIPER_BLOCKED_PREFIXES)


def tts_defaults_public() -> dict:
    return {
        "engine": DEFAULT_ENGINE,
        "voice": DEFAULT_VOICE,
        "speed": DEFAULT_SPEED,
        "language": DEFAULT_LANGUAGE,
        "fallbacks": [
            {
                "engine": "kokoro",
                "voice": KOKORO_FALLBACK_VOICE,
                "license": "Apache-2.0 weights",
            },
            {
                "engine": "piper",
                "voice": PIPER_DEFAULT_VOICE,
                "license": "public domain",
            },
        ],
        "blocked": [
            {
                "engine": "piper",
                "voice": "en_US-ryan",
                "reason": "CC BY-NC-SA — not bundled, not a default",
            }
        ],
        "chunked_per_scene": True,
        "cpu_chunk_max_words": CPU_CHUNK_MAX_WORDS,
    }
