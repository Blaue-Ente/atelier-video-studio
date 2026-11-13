from __future__ import annotations

from typing import Any


def engine_public_info(
    engine,
    *,
    kind: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    installed = bool(engine.installed())
    info = {
        "id": engine.id,
        "display_name": engine.display_name,
        "docs_url": engine.docs_url,
        "unverified": bool(getattr(engine, "unverified", False)),
        "kind": kind,
        "installed": installed,
        "has_key": bool(engine.has_key()),
        "voices": engine.voices() if installed or engine.id in {"elevenlabs", "kokoro", "piper"} else [],
        "install_hint": engine.install_hint(),
        "status": "ready" if installed and engine.has_key() else ("not installed" if not installed else "missing key"),
    }
    if extra:
        info.update(extra)
    return info
