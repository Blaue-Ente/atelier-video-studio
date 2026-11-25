"""The clip writer: hears the song as data (sections, lyrics with times, energy) and scripts every shot."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.llm import JsonLLM
from app.musicvideo.analysis import SongAnalysis
from app.musicvideo.package import SongPackage
from app.musicvideo.shots import Shot

SYSTEM = """You are the director and screenwriter of a music video. You cannot hear the song, so it is given to you as data:
sections with start/end seconds, energy (0 quiet .. 1 loudest), the lyric lines sung in each, and a fixed list of shot slots.
Write ONE coherent clip: a concept that grows from the lyrics and the genre, a consistent look, a small cast, and a picture for EVERY slot.

Return ONLY JSON:
{"concept": "2-4 sentences", "look": "one line: palette, light, lens, era, texture (no art-style names, no artist names)",
 "cast": [{"id": "short-id", "name": "...", "look": "age, build, face, hair, clothes - the same in every shot"}],
 "shots": [{"id": "<slot id>", "prompt": "...", "subject": ["cast ids on screen"], "camera": "wide|medium|close|extreme close|low angle|high angle|over shoulder|tracking", "action": "what moves, for moving slots"}]}

Rules:
- One entry in "shots" for every slot id, same ids, same order.
- prompt: English, 15-45 words, only what the camera sees: people by their cast look, place, light, action, mood. Never put lyrics, words, signs, captions or letters in the picture.
- Follow the song: quiet sections calmer and wider, choruses the strongest images, the loudest section is the climax, the outro resolves.
- Lines repeat in choruses; vary the angle and moment, do not repeat the same picture.
- Slots marked "moving" become short video clips: give them an action that reads in 2-6 seconds (walking, turning, raising a glass, rain falling, lights passing). Still slots need a strong frozen moment.
- Keep the cast and places consistent across the clip. 1-3 cast members.
- Respect the producer notes.
"""


class CastLLM(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    name: str = ""
    look: str = ""


class ClipShotLLM(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    prompt: str = ""
    subject: list[str] = Field(default_factory=list)
    camera: str = ""
    action: str = ""

    @field_validator("subject", mode="before")
    @classmethod
    def _subjects(cls, value: Any) -> list:
        if isinstance(value, str):
            return [value] if value.strip() else []
        return [str(v) for v in value if str(v).strip()] if isinstance(value, list) else []

    @field_validator("prompt", "camera", "action", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        return value if isinstance(value, str) else ("" if value is None else str(value))


class ClipScriptLLM(BaseModel):
    model_config = ConfigDict(extra="ignore")
    concept: str = ""
    look: str = ""
    cast: list[CastLLM] = Field(default_factory=list)
    shots: list[ClipShotLLM] = Field(default_factory=list)

    @field_validator("cast", "shots", mode="before")
    @classmethod
    def _lists(cls, value: Any) -> list:
        return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def brief(package: SongPackage, analysis: SongAnalysis, shots: list[Shot], notes: str = "") -> str:
    sections = []
    for section in analysis.sections:
        sections.append({
            "id": section.id, "part": section.tag, "start": round(section.start, 1), "end": round(section.end, 1),
            "energy": round(section.energy, 2),
            "lyrics": [f"{l.start:.1f}s {l.text}" for l in section.lines],
        })
    slots = [{"id": s.id, "section": s.section_id, "start": round(s.start, 2), "end": round(s.end, 2),
              "moving": s.motion == "video", "sung": s.lyrics} for s in shots]
    song = {"title": package.title, "artist": package.artist, "genre": package.genre, "style": package.prompt,
            "language": package.language, "bpm": round(analysis.bpm, 1), "key": package.keyscale,
            "duration": round(analysis.duration, 1)}
    return json.dumps({"song": song, "producer_notes": notes or "", "sections": sections, "slots": slots},
                      ensure_ascii=False, indent=1)


async def write_script(llm: JsonLLM, model: str, package: SongPackage, analysis: SongAnalysis, shots: list[Shot],
                       notes: str = "") -> dict[str, Any]:
    """Fill the shots in place. Returns {concept, look, cast, source, missing}."""
    result: ClipScriptLLM | None = None
    status = "skipped"
    if model:
        try:
            parsed, status = await llm.complete(model=model, system=SYSTEM, user=brief(package, analysis, shots, notes),
                                                schema=ClipScriptLLM, temperature=0.7, retries=1)
            result = parsed if isinstance(parsed, ClipScriptLLM) else None
        except Exception as exc:  # the clip still gets made from the fallback
            status = f"{type(exc).__name__}: {getattr(exc, 'message', None) or exc}"[:300]
    by_id = {s.id: s for s in (result.shots if result else [])}
    missing = []
    look = (result.look if result and result.look else "").strip() or _fallback_look(package)
    cast = [c.model_dump() for c in (result.cast if result else [])][:3]
    for shot in shots:
        written = by_id.get(shot.id)
        if written and written.prompt.strip():
            shot.prompt = written.prompt.strip()
            shot.subject = [s for s in written.subject if any(s == c["id"] for c in cast)]
            shot.camera = written.camera.strip()
            shot.action = written.action.strip()
        else:
            missing.append(shot.id)
            shot.prompt = _fallback_prompt(package, analysis, shot)
            shot.camera = shot.camera or ("wide" if shot.kind in {"intro", "outro"} else "medium")
            shot.action = shot.action or "slow drift, light flickers"
    return {"concept": (result.concept if result else "").strip(), "look": look, "cast": cast,
            "source": "llm" if result and len(missing) < len(shots) else "fallback", "status": status,
            "model": model, "missing": missing}


def _fallback_look(package: SongPackage) -> str:
    style = package.prompt or package.genre or "cinematic"
    return f"cinematic music video still, {style}, consistent palette, shallow depth of field"


_MOOD = {"intro": "establishing wide view, calm, anticipation", "verse": "intimate storytelling moment",
         "prechorus": "rising tension, closer framing", "chorus": "peak emotion, bold dynamic composition",
         "bridge": "reflective turn, different angle", "outro": "resolution, the scene fades", "instrumental": "atmosphere, details"}


def _fallback_prompt(package: SongPackage, analysis: SongAnalysis, shot: Shot) -> str:
    line = shot.lyrics[0] if shot.lyrics else ""
    scene = f"scene evoking the line '{line}'" if line else "atmospheric scene"
    return f"{_MOOD.get(shot.kind, 'cinematic moment')}, {scene}, {package.genre or 'music video'}"


def full_prompt(shot: Shot, script: dict[str, Any]) -> str:
    """What the image model gets: the shot, the cast looks of who is on screen, the clip's look."""
    cast = {c["id"]: c for c in script.get("cast") or []}
    people = [f"{cast[s].get('name') or s}: {cast[s].get('look')}" for s in shot.subject if s in cast and cast[s].get("look")]
    parts = [shot.prompt]
    if shot.camera:
        parts.append(f"{shot.camera} shot")
    if people:
        parts.append("; ".join(people))
    if script.get("look"):
        parts.append(script["look"])
    return ". ".join(p.rstrip(". ") for p in parts if p)


def motion_prompt(shot: Shot, script: dict[str, Any]) -> str:
    action = shot.action or "subtle natural motion"
    return f"{action}. {shot.prompt}. Smooth cinematic camera, no text."
