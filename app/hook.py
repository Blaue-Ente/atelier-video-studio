from __future__ import annotations

import re
from typing import Any

from app.beats import decorate_deterministic, snap_cuts_to_words, split_text_with_stamps
from app.llm import DEFAULT_STORYBOARD_MODEL, HookLLM, JsonLLM
from app.projects import MontageProject, SceneState
from app.tts.timestamps import estimate_word_times, tokenize_words

WPS = 2.6
GREETING = re.compile(r"\b(welcome|hey guys|in this video|thanks for watching|subscribe|hello)\b", re.I)
CONCRETE = re.compile(
    r"(\d{1,2}:\d{2}|\b\d+\b|a\.m\.|p\.m\.|apartment|phone|door|alarm|street|alley|window|knock)",
    re.I,
)
QUESTION = re.compile(r"(\?|\bwhy\b|\bwho\b|\bwill you\b|\bstay where\b)", re.I)

SYSTEM = """Write 3 cold-open narration variants for a YouTube episode, 45–65 words each.
Kinds: flash-forward, in_medias_res, contradiction.
Each has text, a 1-line pivot (spoken near 0:25), frame1_prompt matching the thumbnail concept, and implied sfx.
No greeting, no disclaimer in the voice, present tense, one open loop.
Return ONLY JSON: {"variants":[{"kind":"...","text":"...","pivot":"...","frame1_prompt":"...","sfx":[{"id":"phone_buzz","at_word":"..."}]}]}
"""


def score_variant(text: str, *, title: str, thumbnail: str, frame1: str) -> dict[str, Any]:
    words = tokenize_words(text)
    checks = {
        "concrete_first_sentence": bool(CONCRETE.search((text or "").split(".")[0] if text else "")),
        "stake_by_word_15": _stake(words),
        "title_promise": _overlap(text, title) >= 1,
        "one_open_loop": bool(QUESTION.search(text) or "stay" in (text or "").lower() or "later" in (text or "").lower()),
        "no_greeting": not GREETING.search(text or ""),
        "duration_le_30s": (len(words) / WPS) <= 30.5,
        "frame1_matches_thumbnail": _overlap(frame1 or text, thumbnail or title) >= 1,
    }
    score = sum(1 for ok in checks.values() if ok)
    return {"score": score, "max": 7, "checks": checks, "words": len(words), "seconds": round(len(words) / WPS, 1)}


def _stake(words: list[str]) -> bool:
    head = " ".join(words[:15]).lower()
    return any(token in head for token in ("not", "dark", "stay", "knock", "fail", "dead", "alarm", "run", "don't", "does"))


def _overlap(a: str, b: str) -> int:
    skip = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "your", "you", "is"}
    wa = {w.lower().strip(".,!?") for w in tokenize_words(a) if w.lower().strip(".,!?") not in skip and len(w) > 2}
    wb = {w.lower().strip(".,!?") for w in tokenize_words(b) if w.lower().strip(".,!?") not in skip and len(w) > 2}
    return len(wa & wb)


def fallback_variants(script: str, title: str, thumbnail: str) -> list[dict[str, Any]]:
    body = " ".join((script or "").split())
    first = body[:280] or f"6:52 a.m. {title}."
    return [
        {
            "kind": "flash-forward",
            "text": (
                "Twelve hours later you will be running the stairwell in amber light. "
                "Right now it is 6:52 a.m. and the alarm does not ring. "
                f"Your phone lights up: Apartment 3008. Stay where you are. {title}."
            ),
            "pivot": "The message is already on the screen. You have not moved yet.",
            "frame1_prompt": thumbnail or "stylized phone lighting up on a nightstand, no text",
            "sfx": [{"id": "phone_buzz", "at_word": "lights", "gain_db": -6}],
        },
        {
            "kind": "in_medias_res",
            "text": (
                "6:52 a.m. Your alarm does not ring. The hallway lights die. "
                "A knock hits a door that is not yours. "
                "The phone screen holds one line you will spend the episode proving."
            ),
            "pivot": "If you stay, you find out who wrote it.",
            "frame1_prompt": thumbnail or "dark bedroom, phone face-down, stylized",
            "sfx": [{"id": "knock", "at_word": "knock", "gain_db": -4}],
        },
        {
            "kind": "contradiction",
            "text": (
                f"{title} should be impossible at sunrise. It just happened. "
                "The grid hum falls out of the walls. You read the message twice and still do not stand up."
            ),
            "pivot": "The open question is not the dark. It is who already knows your floor.",
            "frame1_prompt": thumbnail or "city windows going dark, stylized night",
            "sfx": [{"id": "power_down", "at_word": "hum", "gain_db": -10}],
        },
        {"kind": "unused", "text": first, "pivot": "", "frame1_prompt": thumbnail, "sfx": []},
    ][:3]


async def propose_hooks(
    project: MontageProject,
    llm: JsonLLM,
    *,
    title: str,
    thumbnail: str,
    model: str | None = None,
) -> dict[str, Any]:
    used = (model or project.storyboard_model or DEFAULT_STORYBOARD_MODEL).strip()
    try:
        parsed, _status = await llm.complete(
            model=used,
            system=SYSTEM,
            user=(
                f"TITLE: {title}\nTHUMBNAIL: {thumbnail}\nSCRIPT:\n{(project.script or '')[:4000]}"
            ),
            schema=HookLLM,
            retries=1,
        )
    except Exception as exc:  # noqa: BLE001 - any failure falls back to template hooks, with the reason
        parsed, _status = None, (str(exc) or type(exc).__name__)[:160]
    source = "llm"
    raw = []
    if parsed and parsed.variants:
        raw = [item.model_dump() for item in parsed.variants]
    else:
        raw = fallback_variants(project.script, title, thumbnail)
        source = "fallback"
    while len(raw) < 3:
        raw.extend(fallback_variants(project.script, title, thumbnail))
    variants = []
    for item in raw[:3]:
        text = str(item.get("text") or "").strip()
        scored = score_variant(
            text,
            title=title,
            thumbnail=thumbnail,
            frame1=str(item.get("frame1_prompt") or ""),
        )
        variants.append({**item, **scored})
    extra = dict(project.extra or {})
    extra["hook_variants"] = variants
    extra["youtube_title"] = title
    extra["thumbnail"] = thumbnail
    extra["hook_source"] = source
    project.extra = extra
    reason = _status if source == "fallback" and _status not in ("ok", "plain text") else None
    return {"variants": variants, "source": source, "model": used, "reason": reason}


def apply_hook(project: MontageProject, index: int = 0) -> MontageProject:
    variants = (project.extra or {}).get("hook_variants") or []
    if not variants:
        raise ValueError("No hook variants. Run Hook Builder first.")
    if index < 0 or index >= len(variants):
        raise ValueError("Hook variant index is out of range.")
    variant = variants[index]
    text = str(variant.get("text") or "").strip()
    duration = max(8.0, len(tokenize_words(text)) / WPS)
    stamps = estimate_word_times(text, duration)
    beats = split_text_with_stamps(text, stamps, scene_id="s00-hook")
    snap_cuts_to_words(beats, stamps)
    decorate_deterministic(beats, character_id=project.character_id or "ej-bailey")
    for i, beat in enumerate(beats):
        beat.is_hook = True
        beat.motion = "punch_in" if i % 2 == 0 else "push_in"
        if beat.duration > 3.0:
            beat.end = round(beat.start + 3.0, 3)
        if i + 1 < len(beats):
            beats[i + 1].start = max(beats[i + 1].start, beat.end)
    if beats:
        beats[0].overlay = {"kind": "lower_third", "text": "A fictional story"}
        implied = variant.get("sfx") or []
        if implied:
            beats[0].sfx = list(implied)
    scene = SceneState(
        id="s00-hook",
        title="Hook",
        text=text,
        shot_prompt=str(variant.get("frame1_prompt") or beats[0].prompt if beats else text),
        duration=round(beats[-1].end, 3) if beats else duration,
        beats=beats,
    )
    others = [item for item in project.scenes if item.id != "s00-hook"]
    project.scenes = [scene, *others]
    extra = dict(project.extra or {})
    extra["applied_hook"] = index
    project.extra = extra
    return project
