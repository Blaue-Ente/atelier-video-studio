"""Listen to a song for the writer: beat grid, bars, energy, sections and when each lyric line is sung.

Only numpy is needed. Lyric times come, best first, from the song package, from Whisper on the vocal
stem (aligned to the known lyrics, so recognition errors never reach the text), or from an estimate
inside the sections.
"""

from __future__ import annotations

import difflib
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from app.errors import ValidationFailed
from app.musicvideo.package import SongPackage, parse_sections, section_kind

SR = 22050
HOP = 512
N_FFT = 2048
ENV_RATE = SR / HOP

# (words, start, end) for every recognised word.
Recogniser = Callable[[Path, str], list[tuple[str, float, float]]]


@dataclass
class LyricLine:
    text: str
    start: float
    end: float
    confidence: float = 0.0
    words: list[dict[str, Any]] = field(default_factory=list)  # {"text", "start", "end"} when the package has them

    def to_dict(self) -> dict[str, Any]:
        out = {"text": self.text, "start": round(self.start, 3), "end": round(self.end, 3),
               "confidence": round(self.confidence, 2)}
        if self.words:
            out["words"] = [{"text": w["text"], "start": round(float(w["start"]), 3), "end": round(float(w["end"]), 3)}
                            for w in self.words]
        return out


@dataclass
class Section:
    id: str
    tag: str
    kind: str
    start: float
    end: float
    lines: list[LyricLine] = field(default_factory=list)
    energy: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "tag": self.tag, "kind": self.kind, "start": round(self.start, 3),
                "end": round(self.end, 3), "energy": round(self.energy, 3),
                "lines": [line.to_dict() for line in self.lines]}


@dataclass
class SongAnalysis:
    duration: float
    bpm: float
    beats_per_bar: int
    beats: list[float]
    bars: list[float]
    bar_energy: list[float]
    sections: list[Section]
    lyric_source: str
    warnings: list[str] = field(default_factory=list)

    @property
    def bar_seconds(self) -> float:
        return 60.0 / self.bpm * self.beats_per_bar

    def to_dict(self) -> dict[str, Any]:
        return {
            "duration": round(self.duration, 3),
            "bpm": round(self.bpm, 2),
            "beats_per_bar": self.beats_per_bar,
            "bar_seconds": round(self.bar_seconds, 3),
            "beats": [round(b, 3) for b in self.beats],
            "bars": [round(b, 3) for b in self.bars],
            "bar_energy": [round(e, 3) for e in self.bar_energy],
            "sections": [s.to_dict() for s in self.sections],
            "lyric_source": self.lyric_source,
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SongAnalysis:
        sections = [
            Section(id=s["id"], tag=s["tag"], kind=s["kind"], start=float(s["start"]), end=float(s["end"]),
                    energy=float(s.get("energy") or 0),
                    lines=[LyricLine(l["text"], float(l["start"]), float(l["end"]), float(l.get("confidence") or 0),
                                     list(l.get("words") or []))
                           for l in s.get("lines") or []])
            for s in data.get("sections") or []
        ]
        return cls(duration=float(data["duration"]), bpm=float(data.get("bpm") or 120),
                   beats_per_bar=int(data.get("beats_per_bar") or 4),
                   beats=list(data.get("beats") or []), bars=list(data.get("bars") or []),
                   bar_energy=list(data.get("bar_energy") or []), sections=sections,
                   lyric_source=str(data.get("lyric_source") or "estimate"), warnings=list(data.get("warnings") or []))


SHIFT_ALL_MAX = 10.0   # seconds the whole text may move
SHIFT_LINE_MAX = 5.0   # seconds one line may move on top of that


def line_key(section: Section, index: int) -> str:
    """How a fix names one lyric line: its section id and its place in the section."""
    return f"{section.id}:{index}"


def shift_lines(analysis: SongAnalysis, shift: dict[str, Any] | None) -> SongAnalysis:
    """A copy of the analysis with the user's timing fix applied to line and word times: ``all`` moves every
    line, ``lines`` moves single lines (by ``line_key``) on top of that. Times stay inside the song."""
    copy = SongAnalysis.from_dict(analysis.to_dict())
    if not shift:
        return copy
    every = float(shift.get("all") or 0)
    nudges = {str(k): float(v) for k, v in (shift.get("lines") or {}).items()}

    def move(t: float, by: float) -> float:
        return min(copy.duration, max(0.0, t + by))

    for section in copy.sections:
        for index, line in enumerate(section.lines):
            by = every + nudges.get(line_key(section, index), 0.0)
            if not by:
                continue
            line.start, line.end = move(line.start, by), move(line.end, by)
            line.words = [{**w, "start": move(float(w["start"]), by), "end": move(float(w["end"]), by)} for w in line.words]
    return copy


# ---------------------------------------------------------------- audio

def decode_audio(path: Path, ffmpeg_binary: str = "ffmpeg") -> np.ndarray:
    """Mono float32 at SR through ffmpeg (any format ffmpeg reads)."""
    argv = [ffmpeg_binary, "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    try:
        completed = subprocess.run(argv, capture_output=True, timeout=600,
                                   creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValidationFailed(f"Could not decode {path.name}: {exc}") from exc
    if completed.returncode != 0 or not completed.stdout:
        raise ValidationFailed(f"Could not decode {path.name}: {completed.stderr.decode('utf-8', 'replace')[-400:]}")
    return np.frombuffer(completed.stdout, dtype=np.float32).copy()


def _stft_mag(samples: np.ndarray) -> np.ndarray:
    # Centre the frames (frame i is at i*HOP): an onset then shows up when it happens, not N_FFT earlier.
    samples = np.pad(samples, (N_FFT // 2, N_FFT // 2))
    if samples.size < N_FFT:
        samples = np.pad(samples, (0, N_FFT - samples.size))
    frames = 1 + (samples.size - N_FFT) // HOP
    window = np.hanning(N_FFT).astype(np.float32)
    out = np.empty((frames, N_FFT // 2 + 1), dtype=np.float32)
    step = 2048
    for begin in range(0, frames, step):
        idx = np.arange(begin, min(frames, begin + step))[:, None] * HOP + np.arange(N_FFT)[None, :]
        out[begin:begin + idx.shape[0]] = np.abs(np.fft.rfft(samples[idx] * window, axis=1))
    return out


def onset_envelopes(samples: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(full-band onset strength, low-band (kick) onset strength, RMS) per hop."""
    mag = np.log1p(_stft_mag(samples) * 10.0)
    flux = np.maximum(0.0, np.diff(mag, axis=0, prepend=mag[:1]))
    low_bins = max(2, int(200 / (SR / N_FFT)))
    full = flux.sum(axis=1)
    low = flux[:, :low_bins].sum(axis=1)
    frames = mag.shape[0]
    rms = np.sqrt(np.array([np.mean(samples[i * HOP:i * HOP + N_FFT] ** 2) if i * HOP < samples.size else 0.0
                            for i in range(frames)], dtype=np.float32))

    def norm(x: np.ndarray) -> np.ndarray:
        x = x - np.convolve(x, np.ones(16) / 16, mode="same")  # keep the peaks, drop the slow level
        x = np.maximum(0.0, x)
        top = np.percentile(x, 99) or 1.0
        return np.clip(x / top, 0, 1.5)

    return norm(full), norm(low), rms


def _sample(env: np.ndarray, times: np.ndarray) -> np.ndarray:
    pos = times * ENV_RATE
    return np.interp(pos, np.arange(env.size), env, left=0.0, right=0.0)


def estimate_bpm(env: np.ndarray) -> float:
    """Tempo from the onset autocorrelation, 70-180 BPM."""
    x = env - env.mean()
    ac = np.correlate(x, x, mode="full")[x.size - 1:]
    best, best_score = 120.0, -1.0
    for bpm in np.arange(70.0, 180.0, 0.5):
        lag = ENV_RATE * 60.0 / bpm
        score = np.interp(lag, np.arange(ac.size), ac) + 0.5 * np.interp(2 * lag, np.arange(ac.size), ac)
        if score > best_score:
            best, best_score = float(bpm), float(score)
    return best


def beat_grid(env: np.ndarray, duration: float, bpm: float) -> tuple[float, float]:
    """(refined bpm, phase in seconds) that put a steady grid on the strongest onsets."""
    best = (bpm, 0.0, -1.0)
    for factor in np.linspace(0.985, 1.015, 13):
        candidate = bpm * factor
        period = 60.0 / candidate
        for phase in np.arange(0.0, period, 0.005):
            times = np.arange(phase, duration, period)
            score = float(_sample(env, times).mean()) if times.size else 0.0
            if score > best[2]:
                best = (float(candidate), float(phase), score)
    return best[0], best[1]


def downbeat_offset(low: np.ndarray, full: np.ndarray, beats: np.ndarray, beats_per_bar: int) -> int:
    """Which beat of the grid starts a bar: the one where the kick and the onsets hit hardest."""
    scores = []
    for offset in range(beats_per_bar):
        picks = beats[offset::beats_per_bar]
        scores.append(float(_sample(low, picks).mean() * 2 + _sample(full, picks).mean()) if picks.size else 0.0)
    return int(np.argmax(scores))


# ---------------------------------------------------------------- lyrics

_WORD = re.compile(r"[\w'’-]+", re.UNICODE)


def _norm_words(text: str) -> list[str]:
    return [w.lower().strip("'’-") for w in _WORD.findall(text or "") if w.strip("'’-")]


def align_lines(lines: list[str], recognised: list[tuple[str, float, float]]) -> list[tuple[float, float, float] | None]:
    """Times for known lyric lines from recognised words. Only words that match the known text anchor a line."""
    known: list[tuple[int, str]] = [(i, w) for i, line in enumerate(lines) for w in _norm_words(line)]
    heard = [(w2, s, e) for w, s, e in recognised for w2 in _norm_words(w)[:1]]
    if not known or not heard:
        return [None] * len(lines)
    matcher = difflib.SequenceMatcher(a=[w for _i, w in known], b=[w for w, _s, _e in heard], autojunk=False)
    pair: dict[int, int] = {}  # known word index -> heard word index
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            pair[block.a + k] = block.b + k
    # Loose matches between exact ones (sung words are often misheard by a letter or two).
    last_b = -1
    for a_idx, (_line, word) in enumerate(known):
        if a_idx in pair:
            last_b = pair[a_idx]
            continue
        if len(word) < 4:
            continue
        next_b = min((b for a, b in pair.items() if a > a_idx), default=len(heard))
        for b_idx in range(last_b + 1, min(next_b, last_b + 8)):
            if difflib.SequenceMatcher(a=word, b=heard[b_idx][0]).ratio() >= 0.7:
                pair[a_idx] = b_idx
                last_b = b_idx
                break
    anchors = {a: (heard[b][1], heard[b][2]) for a, b in pair.items()}
    result: list[tuple[float, float, float] | None] = []
    for line_index in range(len(lines)):
        idx = [k for k, (i, _w) in enumerate(known) if i == line_index]
        hits = [anchors[k] for k in idx if k in anchors]
        if not idx or not hits:
            result.append(None)
            continue
        result.append((min(h[0] for h in hits), max(h[1] for h in hits), len(hits) / len(idx)))
    return result


def whisper_recogniser(model_size: str = "small") -> Recogniser:
    def run(path: Path, language: str) -> list[tuple[str, float, float]]:
        from faster_whisper import WhisperModel  # type: ignore

        model = WhisperModel(model_size, device="cpu", compute_type="int8")
        # No VAD: it drops sung vocals as "music". No previous-text conditioning: it loops on choruses.
        segments, _info = model.transcribe(str(path), language=(language or None), word_timestamps=True,
                                           vad_filter=False, beam_size=5, condition_on_previous_text=False)
        words = []
        for segment in segments:
            for word in getattr(segment, "words", None) or []:
                text = str(getattr(word, "word", "") or "").strip()
                if text:
                    words.append((text, float(word.start or 0), float(word.end or 0)))
        return words

    return run


def _line_words(timing: list[dict[str, Any]]) -> list[tuple[str, float, float]]:
    """Timed lines from the package as timed words (spread evenly), so every word can anchor its line."""
    words: list[tuple[str, float, float]] = []
    for item in timing:
        tokens = _norm_words(item["text"])
        if not tokens:
            continue
        step = (float(item["end"]) - float(item["start"])) / len(tokens)
        for k, token in enumerate(tokens):
            words.append((token, float(item["start"]) + k * step, float(item["start"]) + (k + 1) * step))
    return words


def attach_words(sections: list[Section], timing: list[dict[str, Any]]) -> None:
    """Give each timed line the word times of the package line it came from (same text, close start)."""
    pool = [item for item in timing if item.get("words")]
    used: set[int] = set()
    for line in (l for s in sections for l in s.lines):
        target = _norm_words(line.text)
        best = None
        for k, item in enumerate(pool):
            if k in used or _norm_words(item["text"]) != target:
                continue
            gap = abs(float(item["start"]) - line.start)
            if gap <= 0.75 and (best is None or gap < best[0]):
                best = (gap, k)
        if best is not None:
            used.add(best[1])
            line.words = [dict(w) for w in pool[best[1]]["words"]]


def _monotonic(times: list[tuple[float, float, float] | None]) -> list[tuple[float, float, float] | None]:
    """Drop line times that go backwards (a chorus matched to the wrong repeat)."""
    out: list[tuple[float, float, float] | None] = []
    last = -1.0
    for item in times:
        if item and item[0] >= last - 0.05:
            out.append(item)
            last = item[1]
        else:
            out.append(None)
    return out


# ---------------------------------------------------------------- assembly

def _snap(t: float, bars: list[float]) -> int:
    return int(np.argmin([abs(b - t) for b in bars])) if bars else 0


def analyse(
    package: SongPackage,
    *,
    ffmpeg_binary: str = "ffmpeg",
    recogniser: Recogniser | None = None,
    samples: np.ndarray | None = None,
    listen_to_mix: bool = False,
) -> SongAnalysis:
    audio = samples if samples is not None else decode_audio(package.audio, ffmpeg_binary)
    duration = audio.size / SR
    if duration < 5:
        raise ValidationFailed("The song is shorter than 5 seconds.")
    warnings: list[str] = []
    full, low, rms = onset_envelopes(audio)
    bpm = package.bpm or estimate_bpm(full)
    if not package.bpm:
        warnings.append(f"Пакетът няма BPM; изчислено {bpm:.1f} (estimated).")
    bpm, phase = beat_grid(full, duration, bpm)
    period = 60.0 / bpm
    first = phase - period * int(phase / period)
    beats = np.arange(first, duration, period)
    bpb = package.beats_per_bar
    offset = downbeat_offset(low, full, beats, bpb)
    bars = [float(b) for b in beats[offset::bpb]]
    if bars and bars[0] > 0.25:
        # A pickup before the first downbeat belongs to the first bar.
        bars.insert(0, max(0.0, bars[0] - period * bpb))
    bars[0] = 0.0
    if len(bars) > 2 and bars[1] < 0.6 * period * bpb:
        del bars[1]  # a short pickup joins the first full bar
    energy = []
    for i, start in enumerate(bars):
        end = bars[i + 1] if i + 1 < len(bars) else duration
        a, b = int(start * ENV_RATE), max(int(start * ENV_RATE) + 1, int(end * ENV_RATE))
        energy.append(float(rms[a:b].mean()) if b <= rms.size else float(rms[a:].mean() if a < rms.size else 0))
    top = max(energy) or 1.0
    energy = [e / top for e in energy]

    blocks = parse_sections(package.lyrics)
    sung = [b for b in blocks if b["lines"]]
    all_lines = [line for b in sung for line in b["lines"]]
    times: list[tuple[float, float, float] | None] = [None] * len(all_lines)
    source = "estimate"
    if package.lyric_timing and all_lines:
        aligned = _monotonic(align_lines(all_lines, _line_words(package.lyric_timing)))
        if sum(1 for a in aligned if a) >= max(1, len(all_lines) // 2):
            times, source = aligned, "package"
    if source == "estimate" and all_lines and recogniser is not None and (package.vocals or listen_to_mix):
        # Whisper on the full mix misplaces lines by tens of seconds; only the vocal stem is trusted by default.
        target = package.vocals or package.audio
        try:
            heard = recogniser(target, package.language)
            aligned = _monotonic(align_lines(all_lines, heard))
            if sum(1 for a in aligned if a and a[2] >= 0.3) >= max(1, len(all_lines) // 3):
                times, source = aligned, "whisper-vocals" if package.vocals else "whisper-mix"
            else:
                warnings.append("Whisper чу твърде малко от текста; времената на редовете са приблизителни.")
        except Exception as exc:  # recognition is a bonus, never a failure
            warnings.append(f"Разпознаването на текста се провали ({type(exc).__name__}); времената са приблизителни.")
    sections = _build_sections(blocks, all_lines, times, bars, energy, duration, bpb, period)
    if source == "package":
        attach_words(sections, package.lyric_timing)
    if source == "estimate" and all_lines:
        warnings.append("Времената на редовете са разпределени в частите, не са чути.")
    return SongAnalysis(duration=duration, bpm=bpm, beats_per_bar=bpb, beats=[float(b) for b in beats], bars=bars,
                        bar_energy=energy, sections=sections, lyric_source=source, warnings=warnings)


def _interpolate(times: list[tuple[float, float, float] | None], lines: list[str], duration: float,
                 sung_start: float, sung_end: float) -> list[LyricLine]:
    """Fill lines without times between their timed neighbours, by word count."""
    weights = [max(1, len(_norm_words(l))) for l in lines]
    known = [(i, t) for i, t in enumerate(times) if t]
    anchors = [(-1, (sung_start, sung_start, 1.0))] + known + [(len(lines), (sung_end, sung_end, 1.0))]
    out: list[LyricLine] = []
    for (ia, ta), (ib, tb) in zip(anchors, anchors[1:]):
        if ia >= 0:
            out.append(LyricLine(lines[ia], ta[0], ta[1], ta[2]))
        gap = list(range(ia + 1, ib))
        if not gap:
            continue
        span_start, span_end = ta[1], tb[0]
        total = sum(weights[i] for i in gap) or 1
        cursor = span_start
        for i in gap:
            length = (span_end - span_start) * weights[i] / total
            out.append(LyricLine(lines[i], cursor, cursor + length * 0.92, 0.0))
            cursor += length
    return [l for l in out if l.end <= duration + 0.5]


def _build_sections(blocks, all_lines, times, bars, energy, duration, bpb, period) -> list[Section]:
    bar_len = period * bpb
    sections: list[Section] = []
    if not blocks:
        # Instrumental: one section per ~8 bars, kinds from the energy curve.
        size = 8
        for k, i in enumerate(range(0, len(bars), size)):
            j = min(len(bars), i + size)
            e = float(np.mean(energy[i:j])) if j > i else 0.0
            sections.append(Section(id=f"sec{k + 1:02d}", tag=f"Part {k + 1}", kind="chorus" if e > 0.75 else "verse",
                                    start=bars[i], end=bars[j] if j < len(bars) else duration, energy=e))
        return sections

    if any(times):
        first_sung = min(t[0] for t in times if t)
        last_sung = max(t[1] for t in times if t)
    else:
        # Estimate: intro and outro tags without lines get 4 bars each, the rest is sung.
        lead = 4 * bar_len if blocks[0]["lines"] == [] else bar_len
        tail = 4 * bar_len if blocks[-1]["lines"] == [] else 2 * bar_len
        first_sung = min(duration * 0.3, lead)
        last_sung = max(first_sung + bar_len, duration - tail)
    lines = _interpolate(times, all_lines, duration, first_sung, last_sung)

    # Section starts: the first line of each sung block, snapped back to the bar it falls in.
    cursor = 0
    spans: list[tuple[dict, float | None, list[LyricLine]]] = []
    for block in blocks:
        count = len(block["lines"])
        mine = lines[cursor:cursor + count]
        cursor += count
        start = None
        if mine:
            idx = int(np.searchsorted(bars, mine[0].start + 0.2 * period, side="right")) - 1
            start = bars[max(0, idx)]
        spans.append((block, start, mine))
    # Untimed blocks (intro, instrumental, outro without lines) sit between their neighbours.
    resolved: list[float] = []
    for k, (block, start, _mine) in enumerate(spans):
        if start is not None:
            resolved.append(start)
            continue
        prev = resolved[-1] if resolved else None
        nxt = next((s for _b, s, _m in spans[k + 1:] if s is not None), None)
        if prev is None:
            resolved.append(0.0)
        elif nxt is None:
            prev_lines = spans[k - 1][2] if k else []
            end_of_prev = prev_lines[-1].end if prev_lines else prev
            idx = int(np.searchsorted(bars, end_of_prev - 0.1))
            resolved.append(max(prev, bars[min(len(bars) - 1, idx)]))
        else:
            resolved.append(nxt)  # zero length; dropped below
    resolved[0] = 0.0
    for k, (block, _start, mine) in enumerate(spans):
        start = resolved[k]
        end = resolved[k + 1] if k + 1 < len(resolved) else duration
        if end - start < bar_len * 0.5 and not (k == len(spans) - 1):
            # Too short to hold a shot: give its lines to the next section.
            if k + 1 < len(spans):
                spans[k + 1] = (spans[k + 1][0], spans[k + 1][1], mine + spans[k + 1][2])
            continue
        i, j = _snap(start, bars), _snap(end, bars)
        e = float(np.mean(energy[i:max(i + 1, j)])) if energy else 0.0
        if sections and end <= sections[-1].end:
            continue
        sections.append(Section(id=f"sec{len(sections) + 1:02d}", tag=block["tag"], kind=section_kind(block["tag"]),
                                start=max(start, sections[-1].end if sections else 0.0), end=end, lines=mine, energy=e))
    if sections:
        sections[0].start = 0.0
        sections[-1].end = duration
    return sections
