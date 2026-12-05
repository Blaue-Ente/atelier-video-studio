from __future__ import annotations

import csv
import io
from typing import Any

from app.beat_cast import normalize_beat_cast
from app.beats import (
    Beat,
    apply_rules,
    decorate_deterministic,
    flatten_beats,
    plan_reuse,
    scene_id_from_beat_id,
    snap_cuts_to_words,
    split_text_with_stamps,
    stamps_from_scene,
)
from app.character_views import DEFAULT_OUTFIT, identity_text, view_entries
from app.llm import DEFAULT_STORYBOARD_MODEL, JsonLLM, StoryboardLLM
from app.projects import MontageProject, SceneState
from app.tts.timestamps import offset_timestamps, tokenize_words

SYSTEM = """You are the storyboard editor for a narrated YouTube episode.
Return ONLY JSON: {"beats":[...],"bible":{...}}.
Each beat already has id, text, start, end. Fill: key_visual, shot_type, subject, location_id, prompt, motion, transition_in, overlay, sfx, music_cue, reuse_of, is_hook.

Matching rule: the picture shows the key visual word of the line while it is spoken.
Shot types: establishing, wide, medium, close, extreme_close, insert, pov, over_shoulder, reaction, top_down, low_angle, silhouette, black.
Motion: hold, push_in, pull_out, pan_left, pan_right, tilt_up, tilt_down, punch_in, shake, i2v.
transition_in default cut; dip_black only for time jumps.
Phone/screen/message text MUST be overlay {kind:phone_msg,text:...} and MUST NOT appear in prompt. Prompt never asks for letters, watermark, logo, or on-screen text.
Hook beats (first 30s): 1.5–3s, punch_in or push_in.
No two equal shot_type in a row. Character face in 30–50% of beats (subject list). About one new image per two beats (reuse_of).
prompt describes only what the camera sees (people by appearance, place, light, action). Never copy narration sentences or quoted dialogue into it, and never name an art style: the project style sets the look.
subject lists only who is visible in the shot. Use character_id for the hero only when the hero is on screen; anyone else by name.
For each beat list the cast members visible on screen in `cast` with id, view (front|three_quarter|side|back|closeup), outfit and position. Never put someone in a beat they are not in. Put the outfit of each member per scene in `bible.wardrobe`.
Within a scene give each beat an integer `camera` (1, 2, ...): beats filmed from the same spot, with the same background and layout, share a number. Use a new number when the camera moves to another side of the room or to another place.
"""

NEGATIVE_STILL = "text, letters, watermark, logo, extra fingers"


def split_project_beats(project: MontageProject) -> list[Beat]:
    offset = 0.0
    all_beats: list[Beat] = []
    for scene in project.scenes:
        duration = float(scene.duration or 0) or max(0.8, len(tokenize_words(scene.text)) / 2.6)
        stamps = stamps_from_scene(scene.text, scene.timestamps, duration)
        stamps = offset_timestamps(stamps, offset)
        beats = split_text_with_stamps(scene.text, stamps, scene_id=scene.id, timeline_offset=0.0)
        snap_cuts_to_words(beats, stamps, lead=0.15)
        all_beats.extend(beats)
        last = beats[-1].end if beats else offset + duration
        offset = max(offset + duration, last)
    character = project.character_id or "ej-bailey"
    decorate_deterministic(all_beats, character_id=character)
    return all_beats


def attach_beats(project: MontageProject, beats: list[Beat]) -> MontageProject:
    grouped: dict[str, list[Beat]] = {}
    for beat in beats:
        grouped.setdefault(scene_id_from_beat_id(beat.id), []).append(beat)
    for scene in project.scenes:
        scene.beats = grouped.get(scene.id, [])
        if scene.beats and scene.duration is None:
            scene.duration = round(scene.beats[-1].end - scene.beats[0].start, 3)
    extra = dict(project.extra or {})
    extra["beat_count"] = len(beats)
    project.extra = extra
    return project


def merge_llm_beats(base: list[Beat], patches: list[Any]) -> list[Beat]:
    by_id = {}
    for item in patches or []:
        payload = item.model_dump() if hasattr(item, "model_dump") else dict(item)
        if payload.get("id"):
            by_id[payload["id"]] = payload
    for index, beat in enumerate(base):
        patch = by_id.get(beat.id)
        if patch is None and index < len(patches or []):
            item = patches[index]
            patch = item.model_dump() if hasattr(item, "model_dump") else dict(item)
        if not patch:
            continue
        for field in (
            "key_visual",
            "shot_type",
            "location_id",
            "prompt",
            "motion",
            "transition_in",
            "music_cue",
            "reuse_of",
        ):
            if patch.get(field) not in (None, ""):
                setattr(beat, field, patch[field])
        if patch.get("subject"):
            beat.subject = [str(x) for x in patch["subject"] if x]
        if patch.get("cast"):
            beat.cast = [dict(x) for x in patch["cast"] if isinstance(x, dict)]
        if isinstance(patch.get("camera"), int) and not isinstance(patch["camera"], bool):
            beat.camera = patch["camera"]
        if patch.get("overlay"):
            beat.overlay = patch["overlay"]
        if patch.get("sfx"):
            beat.sfx = [x for x in patch["sfx"] if isinstance(x, dict)]
        if "is_hook" in patch:
            beat.is_hook = bool(patch["is_hook"])
        if patch.get("prompt"):
            beat.prompt = patch["prompt"]
        else:
            from app.beats import _safe_prompt

            beat.prompt = _safe_prompt(beat)
    apply_rules(base, character_id=None)
    plan_reuse(base)
    return base


async def build_storyboard(
    project: MontageProject,
    llm: JsonLLM,
    *,
    model: str | None = None,
    regenerate: bool = False,
    consistency: Any = None,
) -> tuple[MontageProject, dict[str, Any]]:
    if regenerate or not flatten_beats(project.scenes):
        beats = split_project_beats(project)
    else:
        beats = flatten_beats(project.scenes)
    used_model = (model or project.storyboard_model or DEFAULT_STORYBOARD_MODEL).strip()
    source = "deterministic"
    note = ""
    if used_model:
        user = json_payload(project, beats)
        block = cast_block(project, consistency) if consistency is not None else ""
        if block:
            user = f"{user}\n\nCast:\n{block}"
        try:
            parsed, status = await llm.complete(
                model=used_model,
                system=SYSTEM,
                user=user,
                schema=StoryboardLLM,
                retries=1,
            )
        except Exception:
            parsed, status = None, "error"
        if parsed and parsed.beats:
            merge_llm_beats(beats, parsed.beats)
            if parsed.bible:
                extra = dict(project.extra or {})
                extra["bible"] = parsed.bible
                project.extra = extra
            _normalize_cast(project, beats, parsed.bible, consistency)
            source = "llm"
        else:
            source = "fallback"
            note = "Invalid storyboard JSON after retry; used deterministic beats."
            for beat in beats:
                if not beat.prompt:
                    beat.prompt = beat.text.split(".")[0][:180]
    attach_beats(project, beats)
    project.storyboard_model = used_model
    extra = dict(project.extra or {})
    extra["storyboard_source"] = source
    if note:
        extra["storyboard_note"] = note
    project.extra = extra
    return project, {"source": source, "note": note, "model": used_model, "beats": len(beats)}


def cast_block(project: MontageProject, consistency: Any) -> str:
    """One line per cast member (the project cast, else its hero) for the storyboard prompt; empty without either."""
    lines = []
    for character_id in project.cast or ([project.character_id] if project.character_id else []):
        try:
            entity = consistency.resolve_character(character_id, project.name)
        except Exception:
            continue
        outfits = [DEFAULT_OUTFIT, *[str(k) for k in (entity.profile.get("outfits") or {}) if k != DEFAULT_OUTFIT]]
        lines.append(f"- {entity.id} ({entity.name}): {identity_text(entity)}; outfits: {', '.join(outfits)}")
    return "\n".join(lines)


def _normalize_cast(project: MontageProject, beats: list[Beat], bible: dict | None, consistency: Any) -> None:
    cast_ids = list(project.cast) or ([project.character_id] if project.character_id else [])
    wardrobe = (bible or {}).get("wardrobe") if isinstance(bible, dict) else None
    outfits_by_id: dict[str, set[str]] = {}
    for character_id in cast_ids:
        outfits = {DEFAULT_OUTFIT}
        try:
            entity = consistency.resolve_character(character_id, project.name) if consistency is not None else None
        except Exception:
            entity = None
        if entity is not None:
            outfits |= {str(k) for k in (entity.profile.get("outfits") or {})}
            outfits |= {entry["outfit"] for entry in view_entries(entity)}
        outfits_by_id[character_id] = outfits
    for beat in beats:
        normalize_beat_cast(
            beat,
            cast_ids=cast_ids,
            wardrobe=wardrobe if isinstance(wardrobe, dict) else {},
            outfits_by_id=outfits_by_id,
            scene_id=scene_id_from_beat_id(beat.id),
        )


def json_payload(project: MontageProject, beats: list[Beat]) -> str:
    import json

    bible = (project.extra or {}).get("bible") or {}
    slim = [
        {
            "id": b.id,
            "text": b.text,
            "start": b.start,
            "end": b.end,
            "is_hook": b.is_hook,
        }
        for b in beats
    ]
    return json.dumps(
        {
            "title": (project.extra or {}).get("youtube_title") or project.name,
            "character_id": project.character_id,
            "bible": bible,
            "beats": slim,
        },
        ensure_ascii=False,
    )


def beats_to_csv(beats: list[Beat]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(
        buf,
        fieldnames=[
            "id",
            "start",
            "end",
            "text",
            "key_visual",
            "shot_type",
            "motion",
            "overlay",
            "sfx",
            "reuse_of",
            "asset_id",
            "is_hook",
        ],
    )
    writer.writeheader()
    for beat in beats:
        writer.writerow(
            {
                "id": beat.id,
                "start": f"{beat.start:.2f}",
                "end": f"{beat.end:.2f}",
                "text": beat.text,
                "key_visual": beat.key_visual,
                "shot_type": beat.shot_type,
                "motion": beat.motion,
                "overlay": (beat.overlay or {}).get("text") if beat.overlay else "",
                "sfx": ",".join(item.get("id", "") for item in beat.sfx),
                "reuse_of": beat.reuse_of or "",
                "asset_id": beat.asset_id or "",
                "is_hook": beat.is_hook,
            }
        )
    return buf.getvalue()


def beats_to_markdown(beats: list[Beat]) -> str:
    lines = [
        "| id | t | line | visual | shot | motion | overlay |",
        "|---|---|---|---|---|---|---|",
    ]
    for beat in beats:
        overlay = (beat.overlay or {}).get("kind") if beat.overlay else ""
        line = beat.text.replace("|", "/")[:80]
        lines.append(
            f"| {beat.id} | {beat.start:.1f}–{beat.end:.1f} | {line} | {beat.key_visual} | "
            f"{beat.shot_type} | {beat.motion} | {overlay} |"
        )
    return "\n".join(lines) + "\n"


def unique_image_beats(beats: list[Beat]) -> list[Beat]:
    return [beat for beat in beats if not beat.reuse_of]


def follow_reuse(beats: list[Beat], source_id: str, old_asset_id: str | None, new_asset_id: str | None) -> None:
    """Beats reusing `source_id` (directly or by a chain) take its new still, unless the owner gave them other media."""
    by_id = {beat.id: beat for beat in beats}
    for beat in beats:
        if beat.id == source_id or beat.asset_id not in (None, "", old_asset_id):
            continue
        current, seen = beat.reuse_of, set()
        while current and current not in seen:
            if current == source_id:
                beat.asset_id = new_asset_id
                break
            seen.add(current)
            parent = by_id.get(current)
            current = parent.reuse_of if parent else None


def apply_reuse_assets(beats: list[Beat]) -> None:
    by_id = {beat.id: beat for beat in beats}
    for beat in beats:
        if beat.asset_id:
            continue
        source_id = beat.reuse_of
        seen: set[str] = set()
        while source_id and source_id not in seen:
            seen.add(source_id)
            source = by_id.get(source_id)
            if not source:
                break
            if source.asset_id:
                beat.asset_id = source.asset_id
                break
            source_id = source.reuse_of
