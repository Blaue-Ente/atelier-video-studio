"""The song package MeloForge hands over (schema meloforge.song/1), plus MeloForge's older song folders."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.errors import ValidationFailed

SCHEMA = "meloforge.song/1"
AUDIO_SUFFIXES = (".wav", ".flac", ".mp3", ".m4a", ".ogg")
_TAG = re.compile(r"^\s*\[([^\]]+)\]\s*$")


@dataclass
class SongPackage:
    folder: Path
    title: str
    audio: Path
    lyrics: str = ""
    bpm: float | None = None
    beats_per_bar: int = 4
    keyscale: str = ""
    duration: float | None = None
    genre: str = ""
    prompt: str = ""
    language: str = "bg"
    artist: str = ""
    song_id: str = ""
    vocals: Path | None = None
    instrumental: Path | None = None
    lyric_timing: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "folder": str(self.folder),
            "title": self.title,
            "audio": str(self.audio),
            "lyrics": self.lyrics,
            "bpm": self.bpm,
            "beats_per_bar": self.beats_per_bar,
            "keyscale": self.keyscale,
            "duration": self.duration,
            "genre": self.genre,
            "prompt": self.prompt,
            "language": self.language,
            "artist": self.artist,
            "song_id": self.song_id,
            "vocals": str(self.vocals) if self.vocals else None,
            "instrumental": str(self.instrumental) if self.instrumental else None,
            "lyric_timing": self.lyric_timing,
        }


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _beats_per_bar(value: Any) -> int:
    text = str(value or "").strip()
    match = re.match(r"(\d+)", text)
    beats = int(match.group(1)) if match else 4
    return beats if 2 <= beats <= 12 else 4


def _inside(folder: Path, name: Any) -> Path | None:
    """A file named by the package, only when it really is inside the package folder."""
    if not name:
        return None
    candidate = (folder / str(name)).resolve()
    try:
        candidate.relative_to(folder.resolve())
    except ValueError:
        raise ValidationFailed(f"Song package names a file outside its folder: {name}")
    return candidate if candidate.is_file() else None


def _first_audio(folder: Path, names: tuple[str, ...]) -> Path | None:
    for name in names:
        for suffix in AUDIO_SUFFIXES:
            path = folder / f"{name}{suffix}"
            if path.is_file():
                return path
    return None


def load_package(song_dir: str | Path) -> SongPackage:
    folder = Path(song_dir).expanduser()
    if folder.is_file():
        folder = folder.parent
    if not folder.is_dir():
        raise ValidationFailed(f"Song folder not found: {song_dir}")
    folder = folder.resolve()
    meta: dict[str, Any] = {}
    song_json = folder / "song.json"
    if song_json.is_file():
        try:
            meta = json.loads(song_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValidationFailed(f"song.json is not valid JSON: {exc}") from exc
    if meta.get("schema") == SCHEMA:
        return _from_schema(folder, meta)
    return _from_legacy(folder, meta)


def _from_schema(folder: Path, meta: dict[str, Any]) -> SongPackage:
    files = meta.get("files") or {}
    audio = _inside(folder, files.get("master")) or _inside(folder, files.get("mp3")) or _first_audio(folder, ("master",))
    if not audio:
        raise ValidationFailed("Song package has no master audio (files.master).")
    timing = []
    for item in meta.get("lyric_timing") or []:
        if isinstance(item, dict) and _num(item.get("end")) is not None and str(item.get("text") or "").strip():
            start = float(item.get("start") or 0)
            entry = {"start": start, "end": float(item["end"]), "text": str(item["text"]).strip()}
            words = [{"text": str(w.get("text") or "").strip(), "start": float(w["start"]), "end": float(w["end"])}
                     for w in item.get("words") or []
                     if isinstance(w, dict) and _num(w.get("start")) is not None and _num(w.get("end")) is not None
                     and str(w.get("text") or "").strip()]
            if words:
                entry["words"] = words  # sung time of every word (MeloForge forced alignment)
            timing.append(entry)
    return SongPackage(
        folder=folder,
        title=str(meta.get("title") or folder.name),
        audio=audio,
        lyrics=str(meta.get("lyrics") or ""),
        bpm=_num(meta.get("bpm")),
        beats_per_bar=_beats_per_bar(meta.get("timesignature")),
        keyscale=str(meta.get("keyscale") or ""),
        duration=_num(meta.get("duration")),
        genre=str(meta.get("genre") or ""),
        prompt=str(meta.get("prompt") or ""),
        language=str(meta.get("language") or "bg"),
        artist=str(meta.get("artist") or ""),
        song_id=str(meta.get("song_id") or ""),
        vocals=_inside(folder, files.get("vocals")),
        instrumental=_inside(folder, files.get("instrumental")),
        lyric_timing=timing,
    )


def _from_legacy(folder: Path, meta: dict[str, Any]) -> SongPackage:
    """MeloForge song folders before the package existed: song.json {payload, metadata} + master.* + lyrics.txt."""
    payload = meta.get("payload") or {}
    metadata = meta.get("metadata") or {}
    audio = _first_audio(folder, ("master", "raw")) or next(
        (p for p in sorted(folder.iterdir()) if p.suffix.lower() in AUDIO_SUFFIXES), None
    )
    if not audio:
        raise ValidationFailed(f"No audio file in {folder}.")
    lyrics = ""
    for candidate in [folder / "lyrics.txt", *sorted(folder.glob("*.lyrics.txt"))]:
        if candidate.is_file():
            lyrics = candidate.read_text(encoding="utf-8")
            break
    lyrics = lyrics or str(metadata.get("lyrics") or payload.get("lyrics") or "")
    genre = metadata.get("genres")
    return SongPackage(
        folder=folder,
        title=str(payload.get("title") or audio.stem),
        audio=audio,
        lyrics="" if lyrics.strip() == "[Instrumental]" else lyrics,
        bpm=_num(metadata.get("bpm") or payload.get("bpm")),
        beats_per_bar=_beats_per_bar(metadata.get("timesignature")),
        keyscale=str(metadata.get("keyscale") or ""),
        duration=_num(metadata.get("duration")),
        genre=str(payload.get("genre") or (genre if genre and genre != "N/A" else "")),
        prompt=str(metadata.get("prompt") or payload.get("prompt") or payload.get("style") or ""),
        language=str(payload.get("language") or "bg"),
        song_id=str(meta.get("job_id") or ""),
        vocals=_first_audio(folder, ("vocals",)),
        instrumental=_first_audio(folder, ("instrumental",)),
    )


def parse_sections(lyrics: str) -> list[dict[str, Any]]:
    """[Verse 1] / [Chorus] blocks in order. Lines before the first tag become a verse."""
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for raw in (lyrics or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        tag = _TAG.match(line)
        if tag:
            current = {"tag": tag.group(1).strip(), "lines": []}
            sections.append(current)
            continue
        if current is None:
            current = {"tag": "Verse", "lines": []}
            sections.append(current)
        current["lines"].append(line)
    return sections


def section_kind(tag: str) -> str:
    text = tag.lower()
    for key, kind in (
        ("pre-chorus", "prechorus"), ("pre chorus", "prechorus"), ("prechorus", "prechorus"),
        ("post-chorus", "chorus"), ("chorus", "chorus"), ("hook", "chorus"), ("refrain", "chorus"),
        ("bridge", "bridge"), ("intro", "intro"), ("outro", "outro"), ("ending", "outro"),
        ("instrumental", "instrumental"), ("solo", "instrumental"), ("break", "instrumental"),
        ("drop", "chorus"), ("verse", "verse"),
    ):
        if key in text:
            return kind
    return "verse"
