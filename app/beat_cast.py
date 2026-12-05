"""Who is visible in a beat, from which side, in which outfit."""

from __future__ import annotations

import re
from typing import Any

from app.beats import scene_id_from_beat_id
from app.character_views import DEFAULT_OUTFIT, DEFAULT_VIEW, VIEWS

POSITIONS: tuple[str, ...] = ("left", "center", "right", "foreground", "background")

_CLOSE_SHOTS = {"close", "extreme_close", "reaction"}


def default_view(shot_type: str, *, nearest: bool) -> str:
    if shot_type in _CLOSE_SHOTS:
        return "closeup"
    if shot_type == "over_shoulder":
        return "back" if nearest else "three_quarter"
    if shot_type == "silhouette":
        return "side"
    return "three_quarter"


def _add_flag(beat, flag: str) -> None:
    if flag not in beat.flags:
        beat.flags.append(flag)


def normalize_beat_cast(
    beat,
    *,
    cast_ids: list[str],
    wardrobe: dict,
    outfits_by_id: dict[str, set[str]],
    scene_id: str,
) -> None:
    """Make the LLM's cast safe: only project cast members, known views, known outfits. Never raises."""
    known = {str(cid).lower(): str(cid) for cid in cast_ids}
    scene_wardrobe = wardrobe.get(scene_id) if isinstance(wardrobe, dict) else None
    if not isinstance(scene_wardrobe, dict):
        scene_wardrobe = {}
    kept: list[dict] = []
    seen: set[str] = set()
    dropped = False
    for item in beat.cast or []:
        raw_id = str(item.get("id") or "").strip() if isinstance(item, dict) else ""
        cid = known.get(raw_id.lower())
        if cid is None:
            dropped = True
            continue
        if cid in seen:
            continue
        seen.add(cid)
        view = str(item.get("view") or "")
        if view not in VIEWS or view == DEFAULT_VIEW:
            view = default_view(beat.shot_type, nearest=not kept)
        outfit = str(item.get("outfit") or "")
        if outfit not in (outfits_by_id.get(cid) or set()):
            outfit = str(scene_wardrobe.get(cid) or "") or DEFAULT_OUTFIT
        position = str(item.get("position") or "")
        kept.append({"id": cid, "view": view, "outfit": outfit, "position": position if position in POSITIONS else ""})
    beat.cast = kept
    if dropped:
        _add_flag(beat, "cast_unknown")


def hero_name_set(hero_id: str, full_name: str = "") -> set[str]:
    full = (full_name or "").lower()
    return ({hero_id.lower(), full, *full.split()}) - {""}


def legacy_cast(beat, hero_id: str, hero_names: set[str]) -> list[dict]:
    """Older projects have no per-beat cast: the hero is in a beat whose subject (or line) names them."""
    if not hero_id or not beat.subject:
        return []
    names = {str(n).lower() for n in hero_names}
    named = any(str(item).strip().lower() in names for item in beat.subject)
    if not named:
        # Deterministic beats only know that someone is on screen; trust the line naming the hero.
        named = bool(set(re.findall(r"[\w'-]+", (beat.text or "").lower())) & names)
    if not named:
        return []
    return [
        {
            "id": hero_id,
            "view": default_view(beat.shot_type, nearest=True),
            "outfit": DEFAULT_OUTFIT,
            "position": "",
        }
    ]


def beat_cast(project, beat, consistency) -> list[dict]:
    """The cast of a beat: its stored cast, else the old subject matching.

    The matching runs for the hero of a hero-only project, and for every member of the project cast when the
    beat has no cast of its own (a character added after the storyboard was made must not vanish from stills).
    """
    if beat.cast:
        return list(beat.cast)
    if project.cast:
        member_ids = [str(cid) for cid in project.cast]
    elif project.character_id:
        member_ids = [project.character_id]
    else:
        return []
    entries: list[dict] = []
    for member_id in member_ids:
        try:
            member = consistency.resolve_character(member_id, project.name)
        except Exception:
            continue
        entries.extend(legacy_cast(beat, member_id, hero_name_set(member_id, member.name)))
    # Only the first entry is "nearest" for an over-the-shoulder shot; the legacy default says nearest.
    for position, entry in enumerate(entries):
        if position:
            entry["view"] = default_view(beat.shot_type, nearest=False)
    return entries


def camera_anchor(beats: list, beat):
    """The first generated beat of the same scene and camera, unless that is `beat` itself (or it has no camera)."""
    if beat.camera is None:
        return None
    scene = scene_id_from_beat_id(beat.id)
    for other in beats:
        if other.reuse_of:
            continue  # a reusing beat is never generated, so it cannot be the anchor (its asset may be from elsewhere)
        if other.camera == beat.camera and scene_id_from_beat_id(other.id) == scene:
            return None if other is beat else other
    return None


def camera_first_order(beats: list) -> list:
    """Within each scene the first beat of every camera comes before the rest, so its still exists as an anchor.

    Scenes keep their order and so do beats inside each group.
    """
    ordered: list = []
    scenes: dict[str, list] = {}
    for beat in beats:
        scenes.setdefault(scene_id_from_beat_id(beat.id), []).append(beat)
    for group in scenes.values():
        firsts: list = []
        seen: set[int] = set()
        for beat in group:
            if beat.camera is not None and beat.camera not in seen:
                seen.add(beat.camera)
                firsts.append(beat)
        ordered.extend(firsts)
        ordered.extend(beat for beat in group if not any(beat is first for first in firsts))
    return ordered
