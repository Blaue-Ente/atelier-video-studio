from __future__ import annotations

import re
from pathlib import Path

from app.tts.base import WordTimestamp
from app.wavutil import wav_duration

_WORD = re.compile(r"\S+")
WORDS_PER_SEC = 2.7


def tokenize_words(text: str) -> list[str]:
    return _WORD.findall(text or "")


def estimate_duration(text: str) -> float:
    words = tokenize_words(text)
    if not words:
        return 0.8
    return max(0.8, len(words) / WORDS_PER_SEC)


def estimate_word_times(text: str, duration: float) -> list[WordTimestamp]:
    words = tokenize_words(text)
    duration = max(0.05, float(duration or 0))
    if not words:
        return []
    unit = duration / len(words)
    stamps: list[WordTimestamp] = []
    cursor = 0.0
    for word in words:
        start = round(cursor, 3)
        end = round(cursor + unit, 3)
        stamps.append(WordTimestamp(word=word, start=start, end=end))
        cursor += unit
    if stamps:
        stamps[-1].end = round(duration, 3)
    return stamps


def offset_timestamps(stamps: list[WordTimestamp], offset: float) -> list[WordTimestamp]:
    return [
        WordTimestamp(word=item.word, start=round(item.start + offset, 3), end=round(item.end + offset, 3))
        for item in stamps
    ]


def timestamps_from_alignment(alignment: dict, duration: float | None = None) -> list[WordTimestamp]:
    """Best-effort parse of ElevenLabs-style character/word alignment payloads."""
    if not alignment:
        return []
    words = alignment.get("words") or alignment.get("word_timestamps")
    if isinstance(words, list) and words:
        out: list[WordTimestamp] = []
        for item in words:
            if isinstance(item, dict):
                word = str(item.get("word") or item.get("text") or "").strip()
                if not word:
                    continue
                start = float(item.get("start") or item.get("start_time") or 0)
                end = float(item.get("end") or item.get("end_time") or start)
                out.append(WordTimestamp(word=word, start=round(start, 3), end=round(end, 3)))
        if out:
            return out
    chars = alignment.get("characters") or []
    starts = alignment.get("character_start_times_seconds") or alignment.get("start_times") or []
    ends = alignment.get("character_end_times_seconds") or alignment.get("end_times") or []
    if chars and starts:
        buf = ""
        word_start = None
        out = []
        for index, ch in enumerate(chars):
            start = float(starts[index]) if index < len(starts) else 0.0
            end = float(ends[index]) if index < len(ends) else start
            if str(ch).isspace():
                if buf:
                    out.append(WordTimestamp(word=buf, start=round(word_start or start, 3), end=round(end, 3)))
                    buf = ""
                    word_start = None
                continue
            if word_start is None:
                word_start = start
            buf += str(ch)
        if buf:
            out.append(
                WordTimestamp(
                    word=buf,
                    start=round(word_start or 0.0, 3),
                    end=round(float(ends[-1]) if ends else duration or 0.0, 3),
                )
            )
        return out
    return []


def align_with_whisper(wav_path: Path, text: str) -> list[WordTimestamp] | None:
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except Exception:
        return None
    try:
        model = WhisperModel("tiny", device="cpu", compute_type="int8")
        segments, _info = model.transcribe(str(wav_path), word_timestamps=True)
        stamps: list[WordTimestamp] = []
        for segment in segments:
            for word in getattr(segment, "words", None) or []:
                token = str(getattr(word, "word", "") or "").strip()
                if not token:
                    continue
                stamps.append(
                    WordTimestamp(
                        word=token,
                        start=round(float(getattr(word, "start", 0.0) or 0.0), 3),
                        end=round(float(getattr(word, "end", 0.0) or 0.0), 3),
                    )
                )
        return stamps or None
    except Exception:
        return None


def timestamps_for_audio(wav_path: Path, text: str, engine_stamps: list[WordTimestamp] | None = None) -> list[WordTimestamp]:
    duration = wav_duration(wav_path) if wav_path.is_file() else estimate_duration(text)
    if engine_stamps:
        return engine_stamps
    aligned = align_with_whisper(wav_path, text)
    if aligned:
        return aligned
    return estimate_word_times(text, duration)


def srt_timestamp(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int(round((seconds - int(seconds)) * 1000))
    if millis == 1000:
        secs += 1
        millis = 0
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def timestamps_to_srt(stamps: list[WordTimestamp], *, words_per_cue: int = 8) -> str:
    if not stamps:
        return ""
    cues: list[list[WordTimestamp]] = []
    current: list[WordTimestamp] = []
    for stamp in stamps:
        current.append(stamp)
        end_sentence = stamp.word[-1:] in ".!?…"
        if len(current) >= words_per_cue or end_sentence:
            cues.append(current)
            current = []
    if current:
        cues.append(current)
    lines = []
    for index, cue in enumerate(cues, start=1):
        start = cue[0].start
        end = max(cue[-1].end, start + 0.4)
        text = " ".join(item.word for item in cue)
        lines.append(str(index))
        lines.append(f"{srt_timestamp(start)} --> {srt_timestamp(end)}")
        lines.append(text)
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def write_srt(path: Path, stamps: list[WordTimestamp]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(timestamps_to_srt(stamps), encoding="utf-8")
    return path
