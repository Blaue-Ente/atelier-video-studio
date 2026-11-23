from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Iterable

from app.tts.base import WordTimestamp


def timestamps_from_kokoro_results(
    results: Iterable[Any],
    *,
    sample_rate: int = 24000,
) -> list[WordTimestamp]:
    """Read Kokoro Result.tokens start_ts/end_ts and accumulate offsets across chunks."""
    offset = 0.0
    stamps: list[WordTimestamp] = []
    rate = max(1, int(sample_rate or 24000))
    for item in results:
        result = _as_result(item)
        audio = result.audio
        duration = _audio_duration(audio, rate)
        tokens = list(getattr(result, "tokens", None) or [])
        stamps.extend(_tokens_to_words(tokens, offset))
        offset += duration
    return stamps


def _as_result(item: Any) -> Any:
    if hasattr(item, "audio"):
        return item
    if isinstance(item, (tuple, list)) and len(item) >= 3:
        return SimpleNamespace(audio=item[2], tokens=getattr(item, "tokens", None) or [])
    return SimpleNamespace(audio=item, tokens=[])


def _audio_duration(audio: Any, rate: int) -> float:
    if audio is None:
        return 0.0
    try:
        import numpy as np  # type: ignore

        arr = np.asarray(audio).reshape(-1)
        return float(arr.size) / rate
    except Exception:
        try:
            return float(len(audio)) / rate
        except Exception:
            return 0.0


def _tokens_to_words(tokens: list[Any], offset: float) -> list[WordTimestamp]:
    words: list[WordTimestamp] = []
    buf = ""
    start: float | None = None
    end = 0.0
    for token in tokens:
        piece = str(
            getattr(token, "text", None)
            or getattr(token, "token", None)
            or getattr(token, "phonemes", None)
            or ""
        )
        ts = float(getattr(token, "start_ts", None) or getattr(token, "start", 0.0) or 0.0)
        te = float(getattr(token, "end_ts", None) or getattr(token, "end", ts) or ts)
        if not piece or piece.isspace():
            _flush(words, buf, start, end, offset)
            buf, start = "", None
            continue
        if start is None:
            start = ts
        buf += piece
        end = te
        # Kokoro/misaki tokens keep the separating space in `whitespace`, not in `text`.
        # Punctuation has no whitespace before the next word, so it stays attached.
        gap = str(getattr(token, "whitespace", "") or "")
        if piece.endswith((" ", "\n")) or gap:
            _flush(words, buf, start, end, offset)
            buf, start = "", None
    _flush(words, buf, start, end, offset)
    return words


def _flush(
    words: list[WordTimestamp],
    buf: str,
    start: float | None,
    end: float,
    offset: float,
) -> None:
    word = (buf or "").strip()
    if not word or start is None:
        return
    words.append(
        WordTimestamp(
            word=word,
            start=round(offset + float(start), 3),
            end=round(offset + max(float(end), float(start)), 3),
        )
    )
