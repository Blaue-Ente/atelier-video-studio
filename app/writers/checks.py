"""Quick checks of a written episode. They inform; they never block."""

from __future__ import annotations

import re

from app.hook import GREETING, WPS

_HEADING = re.compile(r"^#{1,6}\s+")


def _scene_bodies(markdown: str) -> list[str]:
    """Body text under each `##` heading (or the whole text when there are none)."""
    bodies: list[list[str]] = []
    current: list[str] | None = None
    loose: list[str] = []
    for line in (markdown or "").replace("\r\n", "\n").split("\n"):
        if line.startswith("## "):
            current = []
            bodies.append(current)
            continue
        if _HEADING.match(line):
            continue
        (current if current is not None else loose).append(line)
    if not bodies:
        return ["\n".join(loose).strip()]
    return ["\n".join(body).strip() for body in bodies]


def check_episode(markdown: str, *, target: int, serial: bool, ending: str) -> dict:
    bodies = _scene_bodies(markdown)
    words = " ".join(bodies).split()
    count = len(words)
    return {
        "words": count,
        "seconds": round(count / WPS, 1),
        "target_words": target,
        "length_ok": abs(count - target) <= 0.2 * target if target else True,
        "no_greeting": not GREETING.search(" ".join(words[:30])),
        "no_empty_scene": all(body for body in bodies),
        "has_ending": bool((ending or "").strip()) if serial else True,
    }
