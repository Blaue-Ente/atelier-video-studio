"""Writing principles and the system prompts for every stage of the writers room."""

from __future__ import annotations

import re

from app.hook import WPS
from app.writers.formats import WritingFormat

STAGES = ("bible", "outline", "pilot", "scene_plan", "scene", "summary", "style")

_BREAK = re.compile(r"\s*<br\s*/?>\s*", re.I)
_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_GAPS = re.compile(r"\n{3,}")


_SENTENCE = re.compile(r"(?<=[.!?…])\s+")


def trim_words(text: str, limit: int) -> str:
    """Keep whole sentences (and paragraph breaks) up to `limit` words; small models overshoot a lot."""
    if len((text or "").split()) <= limit:
        return text
    kept: list[str] = []
    count = 0
    for paragraph in text.split("\n\n"):
        sentences: list[str] = []
        for sentence in _SENTENCE.split(paragraph.strip()):
            size = len(sentence.split())
            if not size:
                continue
            if count + size > limit:
                break
            sentences.append(sentence)
            count += size
        if sentences:
            kept.append(" ".join(sentences))
        if count >= limit or len(sentences) < len([s for s in _SENTENCE.split(paragraph.strip()) if s.split()]):
            break
    if not kept:
        return " ".join(text.split()[:limit])
    return "\n\n".join(kept)


def clean_text(text: str) -> str:
    """Narration only: models sometimes add <br> or other HTML, which the voice would read."""
    out = _BREAK.sub("\n\n", text or "")
    out = _TAG.sub("", out)
    out = "\n".join(line.strip() for line in out.split("\n"))
    out = _GAPS.sub("\n\n", out)
    out = re.sub(r"(\n\n)+", "\n\n", out)
    return out.strip()


def target_words(minutes: float) -> int:
    """Words the narrator speaks in `minutes` at Atelier's narration rate."""
    return round(float(minutes) * 60 * WPS)


PRINCIPLES = """Storytelling principles (always follow):
- Every character has a want, a deeper need and a flaw; their choices follow from these.
- Every scene changes something. A scene where nothing changes is cut.
- Set up, then pay off. No new rules or helpers appear at the resolution.
- At most two open questions at once. The episode's main question opens at the start.
- Show, don't tell: every scene has one clear picture that an illustrator could draw.
- Opening: the voice starts in the first second, the first sentence is concrete (a time, a place,
  an object, a number), stakes are clear by about 5 seconds, no greeting, no "in this video".
- Written for one narrator's voice: characters' lines are quoted inside the narration.
- Characters keep their names, looks, way of speaking and limits ("never") in every episode."""

SERIAL_RULES = """Mode: SERIAL - one story told across the whole season.
- Three-act season arc. Inciting incident at the end of episode 1. End of act one at about 25%
  of the season, midpoint reversal at about 50%, lowest point at about 75%, climax and
  resolution in the final episode.
- Every episode has its own mini-arc (goal, obstacle, turn) and ends with a cliffhanger that
  opens a sharper question.
- Characters change step by step along their arcs; earlier events are remembered and matter.
- No episode repeats or contradicts an earlier one."""

EPISODIC_RULES = """Mode: EPISODIC - standalone episodes with the same cast, no season storyline.
- Every episode is standalone and understandable without the others.
- Characters never change: same traits, same voice, same relationships, every time.
- Situations never repeat; each episode finds a new situation for the same people.
- Comedy and drama come from the characters' known traits. For comedy use setup ->
  escalation by the rule of three -> payoff with a twist, and a small button at the end.
- The status quo returns at the end of each episode."""

SHAPES = {
    "bible": (
        '{"logline":"...","world":"...","tone":"...","themes":["..."],"rules":["what never happens"],'
        '"locations":["..."],"characters":[{"name":"...","role":"...","want":"...","need":"...",'
        '"flaw":"...","voice":"how they talk","catchphrases":["..."],"never":["..."],'
        '"look":"short visual description in English","arc":"(serial only)","character_id":null}],'
        '"running_gags":["(episodic only)"]}'
    ),
    "outline": (
        '{"season_arc":"(serial only)","episodes":[{"number":1,"title":"...","logline":"...",'
        '"a_plot":"...","b_plot":"...","beats":["5-8 short events"],"ending":"...",'
        '"characters":["names"],"act":"setup|confrontation|resolution (serial only)"}]}'
    ),
    "pilot": '{"title":"...","scenes":[{"title":"...","text":"narration"}]}',
    "scene_plan": '{"scenes":[{"title":"...","goal":"what changes in this scene","words":120}]}',
    "scene": '{"text":"the narration of this scene only"}',
    "summary": '{"summary":"what happened, 2-4 sentences","changes":["what changed for characters or the world"]}',
    "style": (
        '{"summary":"the style in 2 sentences","hook":"how videos open","structure":"how an episode is built",'
        '"pacing":"words per minute, shot and scene length","voice":"narration voice and wording",'
        '"visuals":"what the pictures look like","do":["..."],"dont":["..."]}'
    ),
}

TASKS = {
    "bible": "Write the series bible: the world, its rules, the tone and every main character.",
    "outline": "Write the season outline: exactly the requested number of episodes, in order.",
    "pilot": (
        "Write a 60-second pilot spot (about 156 spoken words) that sells the series: "
        "the hook, the cast, the world and its central promise, in 2-4 short scenes."
    ),
    "scene_plan": "Plan the scenes of one episode so their word counts add up to the target.",
    "scene": "Write the narration of one scene, close to the requested number of words.",
    "summary": "Summarise the episode for continuity: what happened and what changed.",
    "style": (
        "Study the reference videos the producer likes and write style notes another writer can follow: "
        "how they hook, how episodes are structured, their pace, voice and visuals. Describe the craft only; "
        "do not retell their stories."
    ),
}

STYLE_RULE = (
    "Style references (mandatory: follow their hook, structure, pace and tone; never copy their text, "
    "names, characters or plots):"
)


def _format_block(fmt: WritingFormat) -> str:
    lines = [f"Format: {fmt.name} ({fmt.id}). {fmt.description}".strip()]
    for label, value in (
        ("Point of view", fmt.pov),
        ("Hook", fmt.hook),
        ("Structure", fmt.structure),
        ("Pacing", fmt.pacing),
        ("Episode ending", fmt.ending),
    ):
        if value:
            lines.append(f"{label}: {value}")
    if fmt.do:
        lines.append("Do: " + "; ".join(fmt.do))
    if fmt.dont:
        lines.append("Don't: " + "; ".join(fmt.dont))
    return "\n".join(lines)


def system_prompt(
    stage: str, fmt: WritingFormat, mode: str, feedback: list[str], language: str, style: str = ""
) -> str:
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage}")
    parts = [
        f"[stage:{stage}]",
        "You are the head writer of a YouTube series. " + TASKS[stage],
        PRINCIPLES,
        SERIAL_RULES if mode == "serial" else EPISODIC_RULES,
        _format_block(fmt),
        f"Write in {language or 'English'}. Visual descriptions (look) are always in English.",
    ]
    if style.strip() and stage != "style":
        parts.append(f"{STYLE_RULE}\n{style.strip()}")
    notes = [note.strip() for note in feedback or [] if note and note.strip()]
    if notes:
        parts.append("Producer notes (mandatory):\n" + "\n".join(f"- {note}" for note in notes))
    parts.append("Return ONLY a JSON object of this shape:\n" + SHAPES[stage])
    return "\n\n".join(parts)
