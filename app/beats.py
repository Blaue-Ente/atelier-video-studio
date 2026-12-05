from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from app.tts.base import WordTimestamp
from app.tts.timestamps import estimate_word_times, tokenize_words

SHOT_TYPES = [
    "establishing",
    "wide",
    "medium",
    "close",
    "extreme_close",
    "insert",
    "pov",
    "over_shoulder",
    "reaction",
    "top_down",
    "low_angle",
    "silhouette",
    "black",
]
MOTIONS = [
    "hold",
    "push_in",
    "pull_out",
    "pan_left",
    "pan_right",
    "tilt_up",
    "tilt_down",
    "punch_in",
    "shake",
    "i2v",
]
TRANSITIONS = ["cut", "fade", "dip_black", "whip", "match_cut"]
SHOT_CYCLE = [
    "establishing",
    "medium",
    "insert",
    "close",
    "pov",
    "reaction",
    "wide",
    "over_shoulder",
    "low_angle",
]
HOOK_CYCLE = ["insert", "close", "pov", "reaction", "extreme_close", "medium"]
_TENSION = re.compile(r"\b(but|then|suddenly|except|instead)\b", re.I)
WIDE_FAMILY = {"establishing", "wide", "top_down", "silhouette"}
MED_FAMILY = {"medium", "over_shoulder", "pov", "reaction"}
CLOSE_FAMILY = {"close", "extreme_close", "insert"}
MAX_HOLD_SECS = 8.0
MIN_BEAT_SECS = 1.2
MAX_BEAT_SECS = 6.0
HOOK_WINDOW = 30.0
HOOK_MAX_SECS = 3.0
WORD_LEAD = 0.15
WPS = 2.6

_SENTENCE = re.compile(r"(?<=[.!?…])\s+")
_CLAUSE = re.compile(r"\s*(?:,|\s+(?:and|but|then|or|so|because)\s+)\s*", re.I)
_TIME_JUMP = re.compile(
    r"\b(hours later|days later|next (?:day|morning|night)|twelve hours|flash.?forward|earlier that)\b",
    re.I,
)
_PHONE = re.compile(
    r"(phone|message|texts?\b|sms|lights up|apartment\s+\d+|stay where you are)",
    re.I,
)
_TIME_CARD = re.compile(
    r"\b(\d{1,2}:\d{2}\s*(?:a\.m\.|p\.m\.|am|pm)?|day\s+\d+)\b",
    re.I,
)
_QUOTE = re.compile(r"[“\"]([^”\"]+)[”\"]")
_SCREEN_TEXT = re.compile(r"\b(on[- ]?screen|letters?|watermark|logo)\b", re.I)


@dataclass
class Beat:
    id: str
    text: str
    start: float = 0.0
    end: float = 0.0
    key_visual: str = ""
    shot_type: str = "medium"
    subject: list[str] = field(default_factory=list)
    location_id: str | None = None
    prompt: str = ""
    motion: str = "push_in"
    transition_in: str = "cut"
    overlay: dict | None = None
    sfx: list[dict] = field(default_factory=list)
    music_cue: str | None = None
    reuse_of: str | None = None
    asset_id: str | None = None
    match_score: float | None = None
    flags: list[str] = field(default_factory=list)
    is_hook: bool = False
    cast: list[dict] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)  # asset ids of the stills offered for this beat
    camera: int | None = None  # beats of one scene with the same number are shot from the same camera

    @property
    def duration(self) -> float:
        return max(0.05, float(self.end) - float(self.start))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Beat:
        overlay = data.get("overlay")
        if overlay is not None and not isinstance(overlay, dict):
            overlay = None
        shot = str(data.get("shot_type") or "medium")
        if shot not in SHOT_TYPES:
            shot = "medium"
        motion = str(data.get("motion") or "push_in")
        if motion not in MOTIONS:
            motion = "push_in"
        transition = str(data.get("transition_in") or "cut")
        if transition not in TRANSITIONS:
            transition = "cut"
        return cls(
            id=str(data.get("id") or "b01"),
            text=str(data.get("text") or ""),
            start=float(data.get("start") or 0.0),
            end=float(data.get("end") or 0.0),
            key_visual=str(data.get("key_visual") or ""),
            shot_type=shot,
            subject=[str(x) for x in (data.get("subject") or []) if x],
            location_id=(str(data["location_id"]) if data.get("location_id") else None),
            prompt=str(data.get("prompt") or ""),
            motion=motion,
            transition_in=transition,
            overlay=overlay,
            sfx=[item for item in (data.get("sfx") or []) if isinstance(item, dict)],
            music_cue=(str(data["music_cue"]) if data.get("music_cue") else None),
            reuse_of=(str(data["reuse_of"]) if data.get("reuse_of") else None),
            asset_id=(str(data["asset_id"]) if data.get("asset_id") else None),
            match_score=(float(data["match_score"]) if data.get("match_score") is not None else None),
            flags=[str(x) for x in (data.get("flags") or []) if x],
            is_hook=bool(data.get("is_hook")),
            cast=[dict(item) for item in (data.get("cast") or []) if isinstance(item, dict)]
            if isinstance(data.get("cast"), list)
            else [],
            candidates=[str(x) for x in (data.get("candidates") or []) if x]
            if isinstance(data.get("candidates"), list)
            else [],
            camera=(data["camera"] if isinstance(data.get("camera"), int) and not isinstance(data.get("camera"), bool) else None),
        )


def scene_id_from_beat_id(beat_id: str) -> str:
    match = re.match(r"(.+?)b(\d+)$", beat_id or "")
    return match.group(1) if match else (beat_id or "")


def stamps_from_scene(text: str, timestamps: list[dict] | list[WordTimestamp], duration: float | None) -> list[WordTimestamp]:
    out: list[WordTimestamp] = []
    for item in timestamps or []:
        if isinstance(item, WordTimestamp):
            out.append(item)
            continue
        if isinstance(item, dict) and item.get("word"):
            out.append(
                WordTimestamp(
                    word=str(item["word"]),
                    start=float(item.get("start") or 0),
                    end=float(item.get("end") or 0),
                )
            )
    if out:
        return out
    return estimate_word_times(text, duration or max(0.8, len(tokenize_words(text)) / WPS))


def split_text_with_stamps(
    text: str,
    stamps: list[WordTimestamp],
    *,
    scene_id: str,
    timeline_offset: float = 0.0,
) -> list[Beat]:
    body = (text or "").strip()
    if not body:
        return []
    local = stamps or estimate_word_times(body, max(0.8, len(tokenize_words(body)) / WPS))
    sentences = [part.strip() for part in _SENTENCE.split(body) if part.strip()]
    if not sentences:
        sentences = [body]
    pieces: list[str] = []
    for sentence in sentences:
        words = tokenize_words(sentence)
        dur = _duration_for_text(sentence, local)
        if dur > MAX_BEAT_SECS and ("," in sentence or _CLAUSE.search(sentence)):
            chunks = [part.strip() for part in _CLAUSE.split(sentence) if part.strip()]
            pieces.extend(chunks or [sentence])
        else:
            pieces.append(sentence)
    raw: list[Beat] = []
    cursor = 0
    for index, piece in enumerate(pieces, start=1):
        count = max(1, len(tokenize_words(piece)))
        window = local[cursor : cursor + count] or local[cursor : cursor + 1]
        if not window:
            start = local[-1].end if local else 0.0
            end = start + max(MIN_BEAT_SECS, count / WPS)
        else:
            start = window[0].start
            end = window[-1].end
            cursor += count
        raw.append(
            Beat(
                id=f"{scene_id}b{index:02d}",
                text=piece,
                start=round(start + timeline_offset, 3),
                end=round(max(end, start + 0.4) + timeline_offset, 3),
            )
        )
    merged = _merge_short(raw)
    _reindex(merged, scene_id)
    return merged


def _duration_for_text(text: str, stamps: list[WordTimestamp]) -> float:
    count = len(tokenize_words(text))
    if not stamps or not count:
        return count / WPS
    # Approximate from average word length of the stamp list.
    avg = (stamps[-1].end - stamps[0].start) / max(1, len(stamps))
    return max(0.4, count * avg)


def _merge_short(beats: list[Beat]) -> list[Beat]:
    if not beats:
        return []
    out: list[Beat] = []
    for beat in beats:
        if out and beat.duration < MIN_BEAT_SECS:
            prev = out[-1]
            prev.text = (prev.text + " " + beat.text).strip()
            prev.end = beat.end
            continue
        out.append(beat)
    if len(out) >= 2 and out[-1].duration < MIN_BEAT_SECS:
        prev = out[-2]
        prev.text = (prev.text + " " + out[-1].text).strip()
        prev.end = out[-1].end
        out.pop()
    return out


def _reindex(beats: list[Beat], scene_id: str) -> None:
    for index, beat in enumerate(beats, start=1):
        beat.id = f"{scene_id}b{index:02d}"


def snap_cuts_to_words(beats: list[Beat], stamps: list[WordTimestamp], *, lead: float = WORD_LEAD) -> list[Beat]:
    starts = [item.start for item in stamps]
    if not beats:
        return beats
    for beat in beats:
        if not starts:
            continue
        nearest = min(starts, key=lambda t: abs(t - (beat.start - lead)))
        beat.start = round(max(0.0, nearest - lead), 3)
    for index, beat in enumerate(beats):
        if index + 1 < len(beats):
            beat.end = max(beat.start + 0.4, beats[index + 1].start)
        elif stamps:
            beat.end = max(beat.end, stamps[-1].end, beat.start + 0.4)
    return beats


def decorate_deterministic(beats: list[Beat], *, character_id: str | None = "ej-bailey") -> list[Beat]:
    for index, beat in enumerate(beats):
        beat.is_hook = beat.start < HOOK_WINDOW
        beat.key_visual = beat.key_visual or _key_visual(beat.text)
        cycle = HOOK_CYCLE if beat.is_hook else SHOT_CYCLE
        beat.shot_type = cycle[index % len(cycle)] if beat.shot_type in SHOT_TYPES else cycle[index % len(cycle)]
        if beat.is_hook:
            beat.shot_type = cycle[index % len(cycle)]
            beat.motion = "punch_in" if index % 2 == 0 else "push_in"
            if beat.duration > HOOK_MAX_SECS:
                beat.end = round(beat.start + HOOK_MAX_SECS, 3)
        else:
            beat.motion = ["push_in", "pan_right", "hold", "tilt_up", "pull_out"][index % 5]
        beat.transition_in = "dip_black" if _TIME_JUMP.search(beat.text) else "cut"
        beat.location_id = beat.location_id or _guess_location(beat.text)
        beat.overlay = beat.overlay or _guess_overlay(beat.text)
        beat.sfx = beat.sfx or _guess_sfx(beat.text)
        if "phone" in beat.text.lower() or "buzz" in beat.text.lower() or "lights up" in beat.text.lower():
            if not any(item.get("id") == "phone_buzz" for item in beat.sfx):
                beat.sfx.append({"id": "phone_buzz", "at_word": "lights", "gain_db": -6})
        beat.prompt = _safe_prompt(beat)
        beat.music_cue = beat.music_cue or ("bed_tension_low" if not beat.is_hook else "swell")
        if re.search(r"\b(silence|black|nothing)\b", beat.text, re.I):
            beat.music_cue = "stop"
            beat.shot_type = "black"
        if _TENSION.search(beat.text):
            beat.flags = list(dict.fromkeys([*(beat.flags or []), "tension_turn"]))
    apply_rules(beats, character_id=character_id)
    plan_reuse(beats)
    return beats


def _key_visual(text: str) -> str:
    quoted = _QUOTE.search(text or "")
    if quoted:
        return quoted.group(1)[:80]
    words = tokenize_words(text)
    skip = {
        "the",
        "a",
        "an",
        "and",
        "or",
        "to",
        "of",
        "in",
        "on",
        "you",
        "your",
        "it",
        "is",
        "are",
        "at",
        "for",
    }
    for word in words:
        token = re.sub(r"[^A-Za-z0-9'-]", "", word)
        if token and token.lower() not in skip and (token[0].isupper() or len(token) > 4):
            return token
    return " ".join(words[:3]) or "scene"


def _guess_location(text: str) -> str:
    lowered = (text or "").lower()
    if "apartment" in lowered or "3008" in lowered or "bedroom" in lowered:
        return "apt3008-bedroom"
    if "alley" in lowered or "awning" in lowered:
        return "alley"
    if "radio" in lowered or "dispatch" in lowered:
        return "dispatch"
    return "story-world"


def _guess_overlay(text: str) -> dict | None:
    quoted = _QUOTE.search(text or "")
    if _PHONE.search(text or "") or quoted:
        body = quoted.group(1) if quoted else _PHONE.search(text).group(0)
        if "apartment" in (text or "").lower() or quoted:
            body = quoted.group(1) if quoted else "Apartment 3008. Stay where you are."
        return {"kind": "phone_msg", "text": body[:180]}
    time_hit = _TIME_CARD.search(text or "")
    if time_hit:
        kind = "day_card" if "day" in time_hit.group(0).lower() else "time_card"
        return {"kind": kind, "text": time_hit.group(0)}
    return None


def _guess_sfx(text: str) -> list[dict]:
    lowered = (text or "").lower()
    out: list[dict] = []
    if "knock" in lowered:
        out.append({"id": "knock", "at_word": "knock", "gain_db": -4})
    if "slam" in lowered or "door" in lowered:
        out.append({"id": "knock", "at_word": "door", "gain_db": -8})
    if "dark" in lowered or "power" in lowered or "hum" in lowered:
        out.append({"id": "power_down", "at_word": "dark", "gain_db": -10})
    return out


def _safe_prompt(beat: Beat) -> str:
    text = beat.text
    if beat.overlay and beat.overlay.get("kind") == "phone_msg":
        text = _QUOTE.sub("", text)
        text = re.sub(r"Apartment\s+\d+[^.]*\.?", "a phone screen lighting up", text, flags=re.I)
    text = _SCREEN_TEXT.sub("", text)
    # Quoted words end up painted on signs and screens.
    text = re.sub(r"[“\"][^”\"]*[”\"]", "", text)
    text = re.sub(r"\s+", " ", text).strip(" ,;—-")
    quoted = " ".join(m.group(0) for m in _QUOTE.finditer(beat.text or ""))
    visual = beat.key_visual or ""
    if not visual or (quoted and visual in quoted):
        visual = _key_visual(text)  # a quoted line as the "visual" would be painted on screen
    # No style words here: the project style sets the look ("stylized" turned photoreal dramas into anime).
    return f"{beat.shot_type} shot of {visual}, {text[:160].strip()}, no text, no letters, no watermark".strip()


def apply_rules(beats: list[Beat], *, character_id: str | None = "ej-bailey") -> list[Beat]:
    if not beats:
        return beats
    for index, beat in enumerate(beats):
        if index and beat.shot_type == beats[index - 1].shot_type:
            cycle = HOOK_CYCLE if beat.is_hook else SHOT_CYCLE
            beat.shot_type = cycle[index % len(cycle)]
            if beat.shot_type == beats[index - 1].shot_type:
                beat.shot_type = cycle[(index + 1) % len(cycle)]
        if beat.duration > MAX_HOLD_SECS and beat.motion == "hold":
            beat.motion = "push_in"
            beat.flags = list(dict.fromkeys([*(beat.flags or []), "static_too_long"]))
        if beat.is_hook and beat.duration > HOOK_MAX_SECS:
            beat.end = round(beat.start + HOOK_MAX_SECS, 3)
            if index + 1 < len(beats):
                beats[index + 1].start = max(beats[index + 1].start, beat.end)
        beat.transition_in = beat.transition_in if beat.transition_in in TRANSITIONS else "cut"
        if beat.transition_in == "fade" and not _TIME_JUMP.search(beat.text):
            beat.transition_in = "cut"
        if _TIME_JUMP.search(beat.text):
            beat.transition_in = "dip_black"
        if beat.overlay and beat.overlay.get("kind") == "phone_msg":
            beat.prompt = _safe_prompt(beat)
            if "text" in (beat.prompt or "").lower() and "no text" not in beat.prompt.lower():
                beat.prompt += ", no text, no letters"
        if beat.start < HOOK_WINDOW:
            beat.is_hook = True
    _balance_character(beats, character_id)
    return beats


def _balance_character(beats: list[Beat], character_id: str | None) -> None:
    if not beats or not character_id:
        return
    face_types = {"medium", "close", "extreme_close", "reaction", "over_shoulder", "low_angle"}
    for beat in beats:
        if beat.shot_type in face_types and character_id not in beat.subject:
            beat.subject.append(character_id)
        if beat.shot_type in {"insert", "establishing", "pov", "wide", "black", "silhouette"}:
            beat.subject = [item for item in beat.subject if item != character_id]
    visible = sum(1 for beat in beats if character_id in beat.subject)
    target = max(1, int(round(len(beats) * 0.4)))
    if visible < target:
        for beat in beats:
            if character_id in beat.subject:
                continue
            if beat.shot_type in MED_FAMILY | CLOSE_FAMILY - {"insert"}:
                beat.subject.append(character_id)
                visible += 1
            if visible >= target:
                break
    if visible > len(beats) * 0.5:
        extra = visible - int(len(beats) * 0.5)
        for beat in reversed(beats):
            if extra <= 0:
                break
            if character_id in beat.subject and beat.shot_type in {"wide", "establishing", "insert"}:
                beat.subject = [item for item in beat.subject if item != character_id]
                extra -= 1


def plan_reuse(beats: list[Beat]) -> list[Beat]:
    for index, beat in enumerate(beats):
        if index == 0 or beat.is_hook:
            beat.reuse_of = None
            continue
        prev = beats[index - 1]
        if _same_family(prev.shot_type, beat.shot_type) and prev.location_id == beat.location_id:
            beat.reuse_of = prev.reuse_of or prev.id
            if beat.motion == prev.motion:
                beat.motion = "push_in" if prev.motion != "push_in" else "pan_right"
        elif index % 2 == 1 and prev.location_id == beat.location_id:
            beat.reuse_of = prev.id
        else:
            beat.reuse_of = None
    return beats


def _same_family(a: str, b: str) -> bool:
    for family in (WIDE_FAMILY, MED_FAMILY, CLOSE_FAMILY):
        if a in family and b in family:
            return True
    return False


def flatten_beats(scenes: Iterable[Any]) -> list[Beat]:
    out: list[Beat] = []
    for scene in scenes:
        out.extend(getattr(scene, "beats", None) or [])
    return out


def median_duration(beats: list[Beat]) -> float:
    if not beats:
        return 0.0
    values = sorted(beat.duration for beat in beats)
    mid = len(values) // 2
    if len(values) % 2:
        return values[mid]
    return (values[mid - 1] + values[mid]) / 2.0
