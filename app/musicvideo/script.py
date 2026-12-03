"""The clip writer: hears the song as data (sections, lyrics with times, energy) and scripts every shot."""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.llm import JsonLLM
from app.musicvideo.analysis import SongAnalysis
from app.musicvideo.package import SongPackage
from app.musicvideo.shots import Shot

SYSTEM = """You are the director and screenwriter of a music video. You cannot hear the song, so it is given to you as data:
sections with start/end seconds, energy (0 quiet .. 1 loudest), the lyric lines sung in each, and a fixed list of shot slots.
Write ONE coherent clip: a concept that grows from the lyrics and the genre, a consistent look, a cast, and a picture for EVERY slot.

Return ONLY JSON:
{"concept": "2-4 sentences", "description": "2-3 sentences for the video page, in the song's language","look": "one line: palette, light, lens, era, texture (no art-style names, no artist names)",
 "cast": [{"id": "short-id", "name": "...", "look": "origin, age, build, face, hair, facial hair, clothes with colours - the same in every shot"}],
 "shots": [{"id": "<slot id>", "prompt": "...", "subject": ["cast ids on screen"], "camera": "wide|medium|close|extreme close|low angle|high angle|over shoulder|tracking", "action": "what moves, for moving slots"}]}

Rules:
- One entry in "shots" for every slot id, same ids, same order.
- prompt: English only, 15-45 words, only what the camera sees: people by their cast look (never by name), place, light, action, mood. Never quote or translate lyrics into it; no words, signs, captions or letters in the picture.
- Follow the song: quiet sections calmer and wider, choruses the strongest images, the loudest section is the climax, the outro resolves.
- Lines repeat in choruses; vary the angle and moment, do not repeat the same picture. Every prompt is different.
- Mix the shot types: about a third of the slots show no people or one person only (the place, the weather, objects and details: hands, glasses, an instrument, a door, a window); crowds only where the song is at its loudest.
- Slots marked "moving" become short video clips: give them an action that reads in 2-6 seconds (walking, turning, raising a glass, rain falling, lights passing). Still slots need a strong frozen moment.
- Cast: 3-5 clearly different people who belong to the song's place (see "people" in song): different ages, builds, faces, hair and clothes. Every cast look starts with where they are from (e.g. "Bulgarian villager, 60s, ...").
- Extras without a cast id are described the same way in the prompt: locals of that place, varied ages, faces and clothes. Never leave a crowd undescribed.
- Keep the cast and places consistent across the clip.
- Slots marked "sing" show ONE cast member singing the given line: a close-up portrait, face to camera, mouth clearly visible, no other faces. Pick the cast member who fits the line.
- If song.singer is given, that person sings every "sing" slot: describe only the place, light and moment around them (their look is added for you) and leave them out of "cast" and "subject". They may appear in other slots only where the story needs the performer.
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
    description: str = ""
    look: str = ""
    cast: list[CastLLM] = Field(default_factory=list)
    shots: list[ClipShotLLM] = Field(default_factory=list)

    @field_validator("cast", "shots", mode="before")
    @classmethod
    def _lists(cls, value: Any) -> list:
        return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def brief(package: SongPackage, analysis: SongAnalysis, shots: list[Shot], notes: str = "",
          fixed: dict[str, Any] | None = None, singer: dict[str, str] | None = None) -> str:
    sections = []
    for section in analysis.sections:
        sections.append({
            "id": section.id, "part": section.tag, "start": round(section.start, 1), "end": round(section.end, 1),
            "energy": round(section.energy, 2),
            "lyrics": [f"{l.start:.1f}s {l.text}" for l in section.lines],
        })
    slots = [{"id": s.id, "section": s.section_id, "start": round(s.start, 2), "end": round(s.end, 2),
              "moving": s.motion == "video", "sing": s.sing, "sung": s.lyrics} for s in shots]
    song = {"title": package.title, "artist": package.artist, "genre": package.genre, "style": package.prompt,
            "language": package.language, "people": people_hint(package), "bpm": round(analysis.bpm, 1), "key": package.keyscale,
            "duration": round(analysis.duration, 1)}
    if singer:
        song["singer"] = singer
    data = {"song": song, "producer_notes": notes or "", "sections": sections, "slots": slots}
    if fixed:
        data["already_decided"] = {**fixed, "instruction": "Keep this concept, look and cast exactly; return them "
                                   "unchanged and write the shots for these slots only."}
    return json.dumps(data, ensure_ascii=False, indent=1)


BATCH = 12  # slots per writer call: small local models drop most slots of a long list
CAMERAS = ["wide", "medium", "close", "low angle", "over shoulder", "high angle", "extreme close", "tracking"]


async def write_script(llm: JsonLLM, model: str, package: SongPackage, analysis: SongAnalysis, shots: list[Shot],
                       notes: str = "", singer: dict[str, str] | None = None) -> dict[str, Any]:
    """Fill the shots in place, a batch of slots per call. Returns {concept, look, cast, source, missing}
    (and ``singer`` when the clip has a constant singer: every sing slot shows that person)."""
    concept, look, cast, description = "", "", [], ""
    by_id: dict[str, ClipShotLLM] = {}
    statuses: list[str] = []
    ids = {s.id for s in shots}
    if model:
        for begin in range(0, len(shots), BATCH):
            chunk = shots[begin:begin + BATCH]
            for _attempt in range(2):
                todo = [s for s in chunk if s.id not in by_id]
                if not todo:
                    break
                fixed = {"concept": concept, "look": look, "cast": cast} if concept or look else None
                try:
                    parsed, status = await llm.complete(model=model, system=SYSTEM,
                                                        user=brief(package, analysis, todo, notes, fixed=fixed,
                                                                   singer=singer),
                                                        schema=ClipScriptLLM, temperature=0.7, retries=1)
                except Exception as exc:  # the clip still gets made from the fallback
                    statuses.append(f"{type(exc).__name__}: {getattr(exc, 'message', None) or exc}"[:300])
                    break
                statuses.append(status)
                if not isinstance(parsed, ClipScriptLLM):
                    continue
                if not (concept or look):
                    concept, look = parsed.concept.strip(), clean_prompt(parsed.look)
                    description = parsed.description.strip()
                    cast = [{**c.model_dump(), "look": clean_prompt(c.look)} for c in parsed.cast][:5]
                for written in parsed.shots:
                    if written.id in ids and clean_prompt(written.prompt):
                        by_id.setdefault(written.id, written)
    look = look or _fallback_look(package)
    cast_ids = {c["id"] for c in cast}
    missing = []
    for shot in shots:
        written = by_id.get(shot.id)
        if written:
            shot.prompt = clean_prompt(written.prompt)
            shot.subject = [s for s in written.subject if s in cast_ids]
            shot.camera = written.camera.strip()
            shot.action = clean_prompt(written.action)
        else:
            missing.append(shot.id)
    _fill_missing(shots, missing, by_id)
    _vary_repeats(shots)
    status = "ok" if statuses and all(s == "ok" for s in statuses) else ("; ".join(dict.fromkeys(statuses)) or "skipped")
    script = {"concept": concept, "description": description, "look": look, "cast": cast, "people": people_hint(package),
              "source": "llm" if by_id else "fallback", "status": status[:300], "model": model, "missing": missing}
    if singer:
        script["singer"] = dict(singer)
    return script


def _fill_missing(shots: list[Shot], missing: list[str], written: dict) -> None:
    """A slot the writer skipped borrows the nearest written slot (same section first) from another angle.
    Lyrics never go into a picture prompt: image models paint them as garbled lettering."""
    done = [s for s in shots if s.id in written]
    for index, shot in enumerate(shots):
        if shot.id not in missing:
            continue
        same = [s for s in done if s.section_id == shot.section_id]
        pool = same or done
        if pool:
            source = min(pool, key=lambda s: abs(shots.index(s) - index))
            shot.prompt = source.prompt
            shot.subject = list(source.subject)
            base = CAMERAS.index(source.camera) if source.camera in CAMERAS else 0
            shot.camera = CAMERAS[(base + 1 + index) % len(CAMERAS)]
            shot.action = source.action or "slow drift, light flickers"
        else:
            shot.prompt = _MOOD.get(shot.kind, "cinematic moment")
            shot.camera = "wide" if shot.kind in {"intro", "outro"} else CAMERAS[index % len(CAMERAS)]
            shot.action = "slow drift, light flickers"


_QUOTED = re.compile(r"[\"“„«][^\"”“»]*[\"”»]|'[^']{3,}'")
_NON_LATIN = re.compile(r"[^\x00-\x7FÀ-ɏ‘-”]+")


def clean_prompt(text: str) -> str:
    """English picture words only: drop quoted lines and non-Latin words (sung lines, Cyrillic names)."""
    text = _QUOTED.sub(" ", text or "")
    text = _NON_LATIN.sub(" ", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([,.;:])", r"\1", text)
    text = re.sub(r"([,;:])(\s*[,;:])+", r"\1", text)
    return text.strip(" ,;:")


# Who lives in the song, by its language: image models default to one face type for "villagers" or "friends".
_PEOPLE = {
    "bg": "Bulgarian and Balkan locals, weathered European faces, varied ages 25-75, different builds, moustaches and beards, "
          "flat caps, wool sweaters, sheepskin vests, mixed clothing colours",
    "ru": "Russian locals, Eastern European faces, varied ages and builds, mixed clothing",
    "uk": "Ukrainian locals, Eastern European faces, varied ages and builds, mixed clothing",
    "sr": "Serbian and Balkan locals, varied ages and builds, mixed clothing",
    "mk": "Macedonian and Balkan locals, varied ages and builds, mixed clothing",
    "ro": "Romanian locals, varied ages and builds, mixed clothing",
    "el": "Greek locals, Mediterranean faces, varied ages and builds, mixed clothing",
    "tr": "Turkish locals, varied ages and builds, mixed clothing",
    "de": "German locals, varied ages and builds, mixed clothing",
    "es": "Spanish locals, varied ages and builds, mixed clothing",
    "it": "Italian locals, varied ages and builds, mixed clothing",
    "fr": "French locals, varied ages and builds, mixed clothing",
}


def people_hint(package: SongPackage) -> str:
    lang = (package.language or "").lower()[:2]
    return _PEOPLE.get(lang, "people of varied ages, builds, faces and clothes")


def _fallback_look(package: SongPackage) -> str:
    style = package.prompt or package.genre or "cinematic"
    return f"cinematic music video still, {style}, consistent palette, shallow depth of field"


_MOOD = {"intro": "establishing wide view, calm, anticipation", "verse": "intimate storytelling moment",
         "prechorus": "rising tension, closer framing", "chorus": "peak emotion, bold dynamic composition",
         "bridge": "reflective turn, different angle", "outro": "resolution, the scene fades", "instrumental": "atmosphere, details"}


_PEOPLE_WORDS = re.compile(r"\b(people|person|man|men|woman|women|friends?|crowd|villagers?|locals?|guests?|regulars?|"
                           r"drinkers?|group|couple|boys?|girls?|children|family|someone|figures?|musicians?|dancers?)\b", re.I)
DETAILS = [
    "close-up detail of hands around a glass on a worn table",
    "the empty place itself in quiet light, no people",
    "an object from the scene in sharp focus, the room soft behind it",
    "view through a window to the weather outside, no people",
    "a single face in profile, half in shadow",
    "feet and floorboards, a shoe tapping the beat",
]


def _vary_repeats(shots: list[Shot]) -> None:
    """Small writers repeat a prompt word for word; a repeat becomes a detail insert from a new angle."""
    seen: dict[str, int] = {}
    for index, shot in enumerate(shots):
        key = re.sub(r"\W+", " ", shot.prompt.lower()).strip()[:90]
        if key in seen:
            detail = DETAILS[(seen[key] - 1) % len(DETAILS)]
            shot.prompt = f"{detail}, in the same place as: {shot.prompt}"
            shot.subject = [] if "no people" in detail else shot.subject[:1]
            shot.camera = "close" if "close" in detail else CAMERAS[index % len(CAMERAS)]
        seen[key] = seen.get(key, 0) + 1


def full_prompt(shot: Shot, script: dict[str, Any]) -> str:
    """What the image model gets: the shot, the cast looks of who is on screen, the clip's look."""
    cast = {c["id"]: c for c in script.get("cast") or []}
    people = [cast[s]["look"] for s in shot.subject if s in cast and cast[s].get("look")]
    parts = [shot.prompt]
    if shot.sing:
        parts.insert(0, "close-up portrait of one person singing, face to the camera, mouth open and clearly visible, "
                        "no other faces")
        # A constant singer's look comes from the library (description + portraits), not from the cast.
        people = [] if script.get("singer") else people[:1]
    if shot.camera and not shot.sing:
        parts.append(f"{shot.camera} shot")
    if people:
        parts.append("; ".join(people))
    if script.get("look"):
        parts.append(script["look"])
    if shot.sing and not people and script.get("people") and not script.get("singer"):
        parts.append(f"the singer is one of: {script['people']}")
    elif script.get("people") and not people and _PEOPLE_WORDS.search(shot.prompt):
        parts.append(f"the people: {script['people']}")
    parts.append("no text or lettering anywhere")
    return ". ".join(p.rstrip(". ") for p in parts if p)


def motion_prompt(shot: Shot, script: dict[str, Any]) -> str:
    action = shot.action or "subtle natural motion"
    return f"{action}. {shot.prompt}. Smooth cinematic camera, no text."
