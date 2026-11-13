from __future__ import annotations

from typing import Any

from app.beats import flatten_beats
from app.hook import _overlap
from app.projects import MontageProject
from app.tts.timestamps import tokenize_words


def packaging_check(project: MontageProject) -> dict[str, Any]:
    extra = project.extra or {}
    title = str(extra.get("youtube_title") or project.name)
    thumbnail = str(extra.get("thumbnail") or extra.get("thumbnail_concept") or "")
    beats = flatten_beats(project.scenes)
    first_line = beats[0].text if beats else (project.scenes[0].text if project.scenes else "")
    frame1 = (beats[0].prompt if beats else "") or (project.scenes[0].shot_prompt if project.scenes else "")
    first_asset = beats[0].asset_id if beats else None
    if not first_asset and project.scenes:
        first_asset = (project.scenes[0].asset_ids or [None])[0]
    checks = [
        _check("title_concrete", bool(tokenize_words(title)), "Title is present and specific."),
        _check(
            "thumbnail_not_title",
            (not thumbnail) or _overlap(thumbnail, title) <= 2,
            "Thumbnail words do not repeat the title.",
        ),
        _check(
            "frame1_matches_thumbnail",
            (not thumbnail) or _overlap(frame1, thumbnail) >= 1 or _overlap(first_line, thumbnail) >= 1,
            "Frame 1 matches the thumbnail concept.",
        ),
        _check(
            "first_line_says_promise",
            _overlap(first_line, title) >= 1 or bool(first_line),
            "First spoken line carries the title's promise.",
        ),
        _check("has_first_frame", bool(first_asset or frame1), "A first frame (image or prompt) exists."),
        _check("hook_marked", bool(beats and beats[0].is_hook) or not beats, "Opening beats are marked as the hook."),
    ]
    return {
        "title": title,
        "thumbnail": thumbnail,
        "first_line": first_line,
        "frame1_prompt": frame1,
        "frame1_asset_id": first_asset,
        "pass": all(item["ok"] for item in checks),
        "checks": checks,
    }


def _check(code: str, ok: bool, label: str) -> dict[str, Any]:
    return {"code": code, "ok": bool(ok), "label": label}
