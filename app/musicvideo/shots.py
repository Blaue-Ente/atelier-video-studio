"""Shot slots on the bar grid. Every cut lands on a bar line; the mode decides which shots move."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from app.musicvideo.analysis import SongAnalysis

MODES = ("stills", "mixed", "video")
# Target shot length in seconds per section kind; rounded to whole bars.
TARGET_SECONDS = {"intro": 6.5, "outro": 7.0, "instrumental": 4.5, "verse": 4.5, "prechorus": 3.5,
                  "bridge": 4.5, "chorus": 2.8}
VIDEO_MIN, VIDEO_MAX = 2, 10  # seconds a generated clip may last (H3 Turbo takes 1-15)


@dataclass
class Shot:
    id: str
    section_id: str
    kind: str  # section kind
    start: float
    end: float
    bar_start: int
    bar_end: int
    energy: float
    lyrics: list[str] = field(default_factory=list)
    motion: str = "still"  # still | video
    prompt: str = ""
    camera: str = ""
    action: str = ""
    subject: list[str] = field(default_factory=list)
    asset_id: str | None = None
    video_path: str | None = None
    video_job_id: str | None = None
    error: str | None = None
    clip_seconds: int | None = None  # set to a length the video model accepts
    sing: bool = False  # a close-up face that sings this shot's line (lip-sync)
    lipsync_path: str | None = None
    still_motion: str = ""  # "parallax" when this still gets the 2.5D move
    pick: bool = False  # a key still: two pictures are made and the user picks one
    alternatives: list[str] = field(default_factory=list)
    note: str = ""  # the user's note for a new picture of this shot

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def video_seconds(self) -> int:
        if self.clip_seconds:
            return int(self.clip_seconds)
        return int(max(VIDEO_MIN, min(VIDEO_MAX, math.ceil(self.duration))))


    def to_dict(self) -> dict[str, Any]:
        return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in self.__dict__.items()}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Shot:
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)


def fit_clip_seconds(shots: list[Shot], supported: list[int] | None) -> None:
    """Each moving shot asks for the shortest clip the model offers that still covers it (else the longest)."""
    for shot in shots:
        shot.clip_seconds = None
        wanted = shot.video_seconds
        if supported:
            options = sorted(int(d) for d in supported if int(d) > 0)
            longer = [d for d in options if d >= wanted]
            shot.clip_seconds = longer[0] if longer else options[-1]


def plan_shots(analysis: SongAnalysis, mode: str = "mixed") -> list[Shot]:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    bars = analysis.bars
    bar_len = analysis.bar_seconds
    shots: list[Shot] = []
    for section in analysis.sections:
        i = _bar_index(bars, section.start)
        j = _bar_index(bars, section.end) if section.end < analysis.duration - 0.05 else len(bars)
        j = max(j, i + 1)
        per = max(1, round(TARGET_SECONDS.get(section.kind, 4.5) / bar_len))
        if section.kind == "chorus" and section.energy < 0.5:
            per = max(per, 2)  # a quiet chorus does not need the fastest cuts
        chunks = list(range(i, j, per))
        # A last chunk shorter than half the cut length joins the one before.
        if len(chunks) > 1 and (j - chunks[-1]) < per / 2:
            chunks.pop()
        for n, a in enumerate(chunks):
            b = chunks[n + 1] if n + 1 < len(chunks) else j
            start = bars[a] if a < len(bars) else analysis.duration
            end = bars[b] if b < len(bars) else analysis.duration
            if end - start < 0.4:
                continue
            lyrics = [l.text for l in section.lines if l.start < end - 0.2 and l.end > start + 0.2]
            energy = analysis.bar_energy[a:b] or [section.energy]
            shots.append(Shot(id=f"sh{len(shots) + 1:03d}", section_id=section.id, kind=section.kind,
                              start=start, end=end, bar_start=a, bar_end=b, energy=sum(energy) / len(energy),
                              lyrics=lyrics))
    if shots:
        shots[0].start = 0.0
        shots[-1].end = analysis.duration
        for prev, cur in zip(shots, shots[1:]):
            cur.start = prev.end  # no gaps, no overlaps: the cut list covers the song exactly
    assign_motion(shots, analysis, mode)
    return shots


def _bar_index(bars: list[float], t: float) -> int:
    best = min(range(len(bars)), key=lambda k: abs(bars[k] - t)) if bars else 0
    return best


def assign_motion(shots: list[Shot], analysis: SongAnalysis, mode: str) -> None:
    if mode == "stills":
        for shot in shots:
            shot.motion = "still"
        return
    if mode == "video":
        for shot in shots:
            shot.motion = "video"
        return
    # mixed: every chorus shot, the loudest non-chorus section's shots, and the opening shot move.
    loudest = max((s for s in analysis.sections if s.kind != "chorus"), key=lambda s: s.energy, default=None)
    for index, shot in enumerate(shots):
        moving = shot.kind == "chorus" or (loudest is not None and shot.section_id == loudest.id and shot.energy > 0.6)
        shot.motion = "video" if moving or index == 0 else "still"


def video_priority(shot: Shot) -> float:
    """Higher stays animated longest when a budget forces shots back to stills."""
    bonus = 1.0 if shot.kind == "chorus" else 0.0
    return shot.energy + bonus + (0.5 if shot.id == "sh001" else 0.0)


def fit_budget(shots: list[Shot], *, still_cost: float, video_cost_per_second: float, fixed_cost: float,
               budget: float | None) -> tuple[float, list[str]]:
    """Turn the least important moving shots back into stills until the estimate fits the budget."""
    def total() -> float:
        return fixed_cost + still_cost * len(shots) + sum(
            video_cost_per_second * s.video_seconds for s in shots if s.motion == "video")

    downgraded: list[str] = []
    if budget is None:
        return total(), downgraded
    moving = sorted((s for s in shots if s.motion == "video"), key=video_priority)
    while total() > budget and moving:
        shot = moving.pop(0)
        shot.motion = "still"
        downgraded.append(shot.id)
    return total(), downgraded
