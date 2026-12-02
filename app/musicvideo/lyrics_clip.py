"""Lyrics clip: a few flat silhouette pictures in one warm duotone, cut every 1-2 bars, slow camera
moves, and the words of the song appearing in the empty part of the frame as they are sung.

The whole clip is ONE Vork scene (2D canvas): every shot is a picture node active in its own time
window with a slow zoom/drift, every lyric line a text node active while it is on screen whose words
fade in at their sung times. Vork renders it in one pass on the GPU; FFmpeg then adds the song,
grain and a light grade. Vork is an external tool: Atelier writes scene JSON and calls the binary.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.llm import JsonLLM
from app.musicvideo.analysis import LyricLine, SongAnalysis
from app.musicvideo.package import SongPackage
from app.musicvideo.render import lyric_display_windows
from app.musicvideo.script import clean_prompt
from app.musicvideo.shots import Shot

DEFAULT_PALETTE = "burnt orange and warm cream"
STYLE = ("flat vector illustration, one solid dark silhouette shape, two-tone duotone colour palette of {palette}, "
         "minimal composition, smooth simple shapes, subtle paper grain texture, soft gradient sky")
SIDE_WORDS = {"left": ("small, standing at the far right edge of the frame",
                       "the open sky and ground continue seamlessly across the whole left two thirds, empty"),
              "right": ("small, standing at the far left edge of the frame",
                        "the open sky and ground continue seamlessly across the whole right two thirds, empty"),
              "top": ("in the lower third of the frame", "the open sky continues seamlessly across the upper half, empty"),
              "bottom": ("in the upper half of the frame", "the plain ground continues seamlessly across the lower third, empty")}
NEGATIVE = ("text, letters, words, captions, watermark, logo, signature, photo, photorealistic, 3d render, detailed face, "
            "busy background, clutter, many colours, split panel, diptych, two panels, border, frame, collage, "
            "centered subject")

LOOK_SYSTEM = """You design the pictures of a lyric video. The song is given as data: its sections and lyric lines.
The video has a fixed number of pictures ("looks"), each reused several times. Every picture is a flat duotone
illustration with ONE dark silhouette subject and a big empty area for the lyrics.

Return ONLY JSON:
{"concept": "1-2 sentences", "palette": "two colours, e.g. 'deep teal and pale gold'", "looks": [{"id": <look id>, "subject": "..."}]}

Rules:
- One entry per look id, same ids.
- subject: English only, 6-18 words: one silhouette subject and a simple setting (a person, a couple, a tree,
  a house, a bicycle, a bird, mountains, a table with glasses...). Only what is seen. Never quote lyrics, no text.
- Follow the lines sung over each look; choruses get the strongest, most iconic subjects.
- Vary the subjects: people, objects and landscapes; wide and close.
- The palette fits the song's mood and genre; warm for happy or folk songs.
"""


class LookLLM(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int
    subject: str = ""

    @field_validator("subject", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        return value if isinstance(value, str) else ("" if value is None else str(value))


class LooksLLM(BaseModel):
    model_config = ConfigDict(extra="ignore")
    concept: str = ""
    palette: str = ""
    looks: list[LookLLM] = Field(default_factory=list)

    @field_validator("looks", mode="before")
    @classmethod
    def _list(cls, value: Any) -> list:
        return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


FALLBACK_SUBJECTS = [
    "a lone figure standing on a hill under a huge sun",
    "a couple dancing, seen from the side",
    "a long table with glasses and bottles",
    "an old tree with wide branches",
    "a small village house with a smoking chimney",
    "a singer with a microphone, head tilted back",
    "birds flying over rolling hills",
    "a man raising a glass, seen in profile",
    "a road winding towards distant mountains",
    "hands holding a cup, close up",
    "a woman with long hair looking at the sky",
    "a guitar leaning against a chair",
]


def look_ids(shots: list[Shot]) -> list[int]:
    return sorted({s.look for s in shots if s.look is not None})


def look_brief(package: SongPackage, analysis: SongAnalysis, shots: list[Shot], notes: str = "") -> str:
    looks = []
    for look in look_ids(shots):
        mine = [s for s in shots if s.look == look]
        lines = list(dict.fromkeys(line for s in mine for line in s.lyrics))
        looks.append({"id": look, "parts": sorted({s.kind for s in mine}), "lines": lines[:6]})
    sections = [{"part": s.tag, "lines": [l.text for l in s.lines]} for s in analysis.sections]
    song = {"title": package.title, "genre": package.genre, "style": package.prompt, "language": package.language}
    return json.dumps({"song": song, "producer_notes": notes or "", "sections": sections, "looks": looks},
                      ensure_ascii=False, indent=1)


def picture_prompt(subject: str, side: str, palette: str) -> str:
    where, empty = SIDE_WORDS.get(side, SIDE_WORDS["left"])
    return (f"{STYLE.format(palette=palette)}. One single seamless wide scene. Silhouette of {subject}, {where}. "
            f"{empty}. No text or lettering anywhere")


async def write_lyric_looks(llm: JsonLLM, model: str, package: SongPackage, analysis: SongAnalysis, shots: list[Shot],
                            notes: str = "") -> dict[str, Any]:
    """One subject per look (the writer, else a fallback list); every shot gets its look's picture prompt."""
    ids = look_ids(shots)
    subjects: dict[int, str] = {}
    concept, palette, status = "", "", "skipped"
    if model and ids:
        try:
            parsed, status = await llm.complete(model=model, system=LOOK_SYSTEM, user=look_brief(package, analysis, shots, notes),
                                                schema=LooksLLM, temperature=0.7, retries=1)
            if isinstance(parsed, LooksLLM):
                concept, palette = parsed.concept.strip(), clean_prompt(parsed.palette)
                for item in parsed.looks:
                    if item.id in ids and clean_prompt(item.subject):
                        subjects.setdefault(item.id, clean_prompt(item.subject))
        except Exception as exc:  # the clip still gets made from the fallback subjects
            status = f"{type(exc).__name__}: {getattr(exc, 'message', None) or exc}"[:300]
    palette = palette or DEFAULT_PALETTE
    missing = [look for look in ids if look not in subjects]
    for n, look in enumerate(missing):
        subjects[look] = FALLBACK_SUBJECTS[(look + n) % len(FALLBACK_SUBJECTS)]
    sides = {s.look: s.space for s in shots if s.look is not None}
    prompts = {str(look): picture_prompt(subjects[look], sides.get(look, "left"), palette) for look in ids}
    for shot in shots:
        if shot.look is not None:
            shot.prompt = prompts[str(shot.look)]
    return {"concept": concept, "description": "", "look": f"flat duotone silhouettes, {palette}", "palette": palette,
            "cast": [], "looks": {str(k): v for k, v in subjects.items()}, "prompts": prompts,
            "source": "llm" if subjects and not missing else ("partial" if len(missing) < len(ids) else "fallback"),
            "status": str(status)[:300], "model": model, "missing": [str(m) for m in missing], "mode": "lyrics"}


# ---------------------------------------------------------------- the Vork scene

_SPACE = re.compile(r"\s+")


def word_times(line: LyricLine) -> list[tuple[float, float]]:
    """(start, end) for every whitespace word of the line: the package's sung times when they fit,
    else spread over the line by length."""
    words = _SPACE.split(line.text.strip())
    sung = line.words or []
    if len(sung) == len(words) and all(w.get("start") is not None for w in sung):
        return [(float(w["start"]), float(w["end"])) for w in sung]
    total = sum(len(w) + 1 for w in words) or 1
    span = max(0.2, line.end - line.start)
    out, cursor = [], line.start
    for w in words:
        length = span * (len(w) + 1) / total
        out.append((cursor, cursor + length))
        cursor += length
    return out


_EDGE = re.compile(r"^[^\w]+|[^\w]+$")


def display_word(word: str) -> str:
    """A word as the clip shows it: no punctuation at its edges. Vork reveals letters word by word but
    always draws punctuation, so a comma would otherwise appear before the word it belongs to."""
    return _EDGE.sub("", word)


_PIECE = re.compile(r"\w+(?:['’]\w+)*")


def vork_pieces(word: str) -> list[str]:
    """How Vork counts words in a text: runs of letters joined by apostrophes; a hyphen splits."""
    return _PIECE.findall(word) or [word]


def read_space(image_path: str, *, portrait: bool, planned: str = "") -> tuple[str, str]:
    """The emptier half of a generated picture (the model does not always leave the side it was asked
    for) and the ink for words there: ("left"|"right" or "top"|"bottom", "dark"|"light")."""
    from PIL import Image, ImageFilter

    with Image.open(image_path) as img:
        grey = img.convert("L").resize((96, 54) if not portrait else (54, 96))
    edges = grey.filter(ImageFilter.FIND_EDGES)
    w, h = grey.size
    # Exactly where _text_box puts the words (with the middle rows a few lines of lyrics take).
    if portrait:
        halves = {"top": (int(w * 0.08), int(h * 0.10), int(w * 0.92), int(h * 0.32)),
                  "bottom": (int(w * 0.08), int(h * 0.66), int(w * 0.92), int(h * 0.88))}
    else:
        halves = {"left": (int(w * 0.06), int(h * 0.30), int(w * 0.46), int(h * 0.70)),
                  "right": (int(w * 0.54), int(h * 0.30), int(w * 0.94), int(h * 0.70))}

    def detail(box: tuple[int, int, int, int]) -> float:
        # Edges catch busy shapes; the spread of brightness catches a big flat silhouette against the sky.
        part = list(edges.crop(box).getdata())
        tone = list(grey.crop(box).getdata())
        mean = sum(tone) / max(1, len(tone))
        spread = (sum((t - mean) ** 2 for t in tone) / max(1, len(tone))) ** 0.5
        return sum(part) / max(1, len(part)) + 0.5 * spread

    scores = {side: detail(box) for side, box in halves.items()}
    best = min(scores, key=scores.get)
    if planned in scores and scores[planned] <= scores[best] * 1.05:
        best = planned  # close enough: keep the side the picture was composed for
    tone = list(grey.crop(halves[best]).getdata())
    light = sum(tone) / max(1, len(tone)) / 255 > 0.6
    return best, ("dark" if light else "light")


def _window(start: float, end: float) -> list[float]:
    return [round(start, 3), round(max(end, start + 1 / 60), 3)]


def _text_box(space: str, width: int, height: int, size: int) -> dict[str, Any]:
    if space in ("left", "right"):
        box_w = width * 0.40
        x = width * 0.06 if space == "left" else width * 0.54
        return {"translation": [round(x), round(height * 0.5 - size * 1.6), 0], "width": round(box_w), "text-align": "left"}
    box_w = width * 0.84
    y = height * 0.12 if space == "top" else height * 0.68
    return {"translation": [round(width * 0.08), round(y), 0], "width": round(box_w), "text-align": "center"}


def build_lyric_scene(shots: list[Shot], analysis: SongAnalysis, pictures: dict[int, str], *, width: int, height: int,
                      fps: int, font: str, duration: float | None = None, lyrics: bool = True,
                      inks: dict[int, str] | None = None) -> dict[str, Any]:
    """Scene JSON for the whole clip. `pictures` maps a look to its image file (relative to the scene);
    `inks` maps a look to "dark" when its empty side is light (dark words read better there)."""
    duration = float(duration or analysis.duration)
    nodes: list[dict[str, Any]] = []
    for index, shot in enumerate(shots):
        picture = pictures.get(shot.look if shot.look is not None else -1)
        if not picture:
            continue
        length = max(0.05, shot.end - shot.start)
        # A slow push in or pull out, with a small drift towards the empty side; alternated per shot.
        push = index % 2 == 0
        drift = width * 0.015 * (-1 if shot.space == "right" else 1)
        a, b = (1.04, 1.10) if push else (1.10, 1.04)
        cx, cy = width / 2, height / 2
        nodes.append({
            "name": f"shot_{shot.id}", "type": "node", "active": _window(shot.start, shot.end),
            "translation": [cx, cy, 0], "scale": [a, a, 1],
            "children": [{"name": f"pic_{shot.id}", "type": "path", "d": f"M{-cx} {-cy}h{width}v{height}h{-width}Z",
                          "fill": {"image": f"look{shot.look}", "fit": "cover"}}],
            "animation": [{"tracks": [
                {"path": ["scale"], "keys": [[0.0, [a, a, 1]], [round(length, 3), [b, b, 1]]]},
                {"path": ["translation"], "keys": [[0.0, [cx, cy, 0]], [round(length, 3), [cx + drift, cy, 0]]]},
            ]}],
        })
    if lyrics:
        lines = [l for s in analysis.sections for l in s.lines]
        short = min(width, height)
        size = round(short * (0.062 if width >= height else 0.05))
        fallback = "left" if width >= height else "bottom"
        for k, (show, hide, line) in enumerate(lyric_display_windows(lines)):
            shown = [(display_word(word), when) for word, when in zip(_SPACE.split(line.text.strip()), word_times(line))]
            shown = [(word, when) for word, when in shown if word]  # a lone dash or "..." is not a word
            if not shown:
                continue
            words = [word for word, _when in shown]
            # Vork's word i is the i-th piece: "well-known" is two pieces, "don't" one.
            # Pieces of one sung word share its time.
            pieces = [start for word, (start, _end) in shown for _piece in vork_pieces(word)]
            # A line crossing a cut is split there: each part sits in the empty side of its own picture.
            parts = [(max(show, s.start), min(hide, s.end), s) for s in shots if s.start < hide and s.end > show]
            parts = [(a, b, s) for a, b, s in parts if b - a >= 0.05] or [(show, hide, None)]
            for n, (start, end, shot) in enumerate(parts):
                tracks = []
                for w, sung in enumerate(pieces):
                    appear = sung - 0.06 - start
                    if appear <= 0.01 or (n == 0 and sung <= pieces[0]):
                        continue  # already sung (or the line's first word, which comes with the line)
                    tracks.append({"path": ["words", w, "opacity"],
                                   "keys": [[0.0, 0.0], [round(appear, 3), 0.0], [round(appear + 0.12, 3), 1.0]]})
                dark = bool(shot and shot.look is not None and (inks or {}).get(shot.look) == "dark")
                shadow = "rgba(255,248,236,0.55)" if dark else "rgba(20,10,4,0.75)"
                nodes.append({
                    "name": f"line_{k:03d}_{n}", "type": "text", "content": " ".join(words), "font": font,
                    "font-size": size, "fill": "#1f1712" if dark else "#fff8ec", "line-height": 1.15,
                    "active": _window(start, end),
                    "filter": f"drop-shadow(0px {max(1, size // 18)}px {max(2, size // 8)}px {shadow})",
                    **_text_box(shot.space if shot and shot.space else fallback, width, height, size),
                    **({"animation": [{"tracks": tracks}]} if tracks else {}),
                })
    images = {f"look{look}": {"file": path} for look, path in pictures.items()}
    return {"version": 2, "composition": {"space": "2d", "viewBox": [0, 0, width, height]},
            "render": {"resolution": [width, height], "fps": fps, "duration": round(duration, 3), "background": "#1a120c"},
            "images": images, "nodes": nodes}


GRADE = ("noise=alls=6:allf=t,eq=contrast=1.04:saturation=0.95,"
         "vignette=PI/5")


def finish_command(ffmpeg: str, video: str, audio: str, dest: str, *, duration: float) -> list[str]:
    """Song + grain + light grade over the Vork picture, cut to the song's length."""
    return [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", video, "-i", audio,
            "-filter_complex", f"[0:v]{GRADE},format=yuv420p[v]", "-map", "[v]", "-map", "1:a:0",
            # Moving grain is noise to the encoder: without a ceiling 3 minutes came out at 835 MB.
            "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-maxrate", "6M", "-bufsize", "12M",
            "-c:a", "aac", "-b:a", "256k",
            "-t", f"{duration:.3f}", "-movflags", "+faststart", dest]
