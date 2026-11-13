from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.paths import Paths

LICENSE = {
    "license": "CC0-1.0",
    "spdx": "CC0-1.0",
    "author": "Atelier (procedural)",
    "note": "Synthesized tones and noise. No third-party samples. Public domain / CC0.",
}

CATALOG = {
    "phone_buzz": {"seconds": 0.7, "kind": "buzz"},
    "knock": {"seconds": 0.55, "kind": "knock"},
    "power_down": {"seconds": 1.4, "kind": "down"},
    "whoosh": {"seconds": 0.5, "kind": "whoosh"},
    "bed_tension_low": {"seconds": 4.0, "kind": "drone"},
}


def ensure_sfx_library(paths: "Paths") -> Path:
    bundled = paths.bundled_media_dir / "sfx"
    runtime = paths.sfx_dir
    bundled.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(parents=True, exist_ok=True)
    for name, spec in CATALOG.items():
        wav = runtime / f"{name}.wav"
        if not wav.is_file():
            _write_clip(wav, spec["kind"], float(spec["seconds"]))
        for folder in (bundled, runtime):
            meta = folder / f"{name}.json"
            if not meta.is_file():
                payload = {**LICENSE, "id": name, "kind": spec["kind"]}
                meta.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    index = bundled / "LICENSE.json"
    if not index.is_file():
        index.write_text(json.dumps({**LICENSE, "files": list(CATALOG)}, indent=2) + "\n", encoding="utf-8")
    return runtime


def resolve_sfx(paths: "Paths", sfx_id: str) -> Path | None:
    name = (sfx_id or "").strip()
    if not name:
        return None
    for folder in (paths.sfx_dir, paths.bundled_media_dir / "sfx"):
        wav = folder / f"{name}.wav"
        if wav.is_file():
            return wav
    return None


def _write_clip(path: Path, kind: str, duration: float, rate: int = 44100) -> None:
    n = max(32, int(rate * duration))
    samples: list[int] = []
    for i in range(n):
        t = i / rate
        env = min(1.0, i / (0.01 * rate)) * min(1.0, (n - i) / (0.04 * rate))
        if kind == "buzz":
            gate = 1.0 if (t % 0.18) < 0.08 else 0.0
            val = 0.35 * math.sin(2 * math.pi * 180 * t) * gate
        elif kind == "knock":
            hits = (0.04, 0.18, 0.32)
            val = 0.0
            for hit in hits:
                dt = t - hit
                if 0 <= dt < 0.045:
                    val += 0.7 * math.sin(2 * math.pi * 90 * dt) * math.exp(-dt * 40)
        elif kind == "down":
            hz = 220 * (1.0 - 0.7 * t / max(0.05, duration))
            val = 0.28 * math.sin(2 * math.pi * hz * t)
        elif kind == "whoosh":
            noise = ((i * 1103515245 + 12345) & 0x7FFFFFFF) / 0x7FFFFFFF - 0.5
            val = 0.4 * noise * math.sin(math.pi * t / max(0.05, duration))
        else:
            val = 0.12 * math.sin(2 * math.pi * 55 * t) + 0.04 * math.sin(2 * math.pi * 82 * t)
        samples.append(int(max(-1.0, min(1.0, val * env)) * 30000))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"".join(struct.pack("<h", s) for s in samples))
