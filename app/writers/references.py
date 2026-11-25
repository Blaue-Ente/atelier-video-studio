"""Style references for a series: videos dropped in a folder and links to videos or channels.

Agents and models read text, not video. Each reference is turned into text and numbers
(transcript, words per minute, shot length, how it opens) plus a few still frames, and the
writers room condenses all of them into style notes that every later prompt follows.
The style is imitated; the content of other people's videos is never copied.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.errors import AtelierError, ValidationFailed
from app.writers.models import _str_list
from app.writers.store import SeriesStore

VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
TRANSCRIPT_CHARS = 6000  # per reference, enough for the style and cheap to send

# url -> {"title", "channel", "duration", "description", "transcript", "videos": [...]}
Fetcher = Callable[[str], dict[str, Any]]
# path -> transcript text
Transcriber = Callable[[Path], str]


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class ReferenceItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    kind: str  # "video" (a file in the folder) or "link"
    source: str  # file name inside references/ or a URL
    notes: str = ""
    added_at: str = ""


class StyleNotes(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary: str = ""
    hook: str = ""
    structure: str = ""
    pacing: str = ""
    voice: str = ""
    visuals: str = ""
    do: list[str] = Field(default_factory=list)
    dont: list[str] = Field(default_factory=list)

    @field_validator("do", "dont", mode="before")
    @classmethod
    def _lists(cls, value: Any) -> list[str]:
        return _str_list(value)

    def as_prompt(self) -> str:
        lines = [self.summary.strip()] if self.summary.strip() else []
        for label, value in (
            ("Hook", self.hook),
            ("Structure", self.structure),
            ("Pacing", self.pacing),
            ("Voice", self.voice),
            ("Visuals", self.visuals),
        ):
            if value.strip():
                lines.append(f"{label}: {value.strip()}")
        if self.do:
            lines.append("Do: " + "; ".join(self.do))
        if self.dont:
            lines.append("Don't: " + "; ".join(self.dont))
        return "\n".join(lines)


def reference_metrics(transcript: str, duration: float, cuts: list[float]) -> dict[str, Any]:
    """Numbers a writer can aim for: speaking rate, shot length and the opening words."""
    words = len((transcript or "").split())
    minutes = duration / 60 if duration else 0
    shots = len(cuts) + 1 if duration else 0
    return {
        "duration_seconds": round(duration, 1),
        "words": words,
        "words_per_minute": round(words / minutes) if minutes else None,
        "shots": shots,
        "avg_shot_seconds": round(duration / shots, 1) if shots else None,
        "hook": " ".join((transcript or "").split()[:45]),
    }


def _item_id(source: str) -> str:
    stem = re.sub(r"[^a-z0-9]+", "-", Path(source).stem.lower() if "://" not in source else source.lower())
    stem = stem.strip("-")[:40] or "ref"
    return f"{stem}-{hashlib.sha1(source.encode('utf-8')).hexdigest()[:6]}"


class ReferenceStore:
    """references/ inside the series folder: the media, references.yaml, and one folder per analysis."""

    def __init__(self, store: SeriesStore) -> None:
        self.store = store

    def folder(self, slug: str) -> Path:
        self.store.load(slug)
        path = self.store.folder(slug) / "references"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _index_path(self, slug: str) -> Path:
        return self.folder(slug) / "references.yaml"

    def items(self, slug: str) -> list[ReferenceItem]:
        path = self._index_path(slug)
        if not path.is_file():
            return []
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise ValidationFailed(f"references.yaml не се чете: {exc}") from exc
        return [ReferenceItem.model_validate(i) for i in (data.get("items") or []) if isinstance(i, dict)]

    def _save(self, slug: str, items: list[ReferenceItem]) -> None:
        text = yaml.safe_dump(
            {"items": [i.model_dump() for i in items]}, allow_unicode=True, sort_keys=False
        )
        self._index_path(slug).write_text(text, encoding="utf-8")

    def scan(self, slug: str) -> list[ReferenceItem]:
        """Register videos the person dropped into the folder; forget ones that were removed."""
        folder = self.folder(slug)
        items = self.items(slug)
        known = {i.source for i in items if i.kind == "video"}
        present = {p.name for p in folder.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES}
        items = [i for i in items if i.kind != "video" or i.source in present]
        for name in sorted(present - known):
            items.append(ReferenceItem(id=_item_id(name), kind="video", source=name, added_at=_now()))
        self._save(slug, items)
        return items

    def add(self, slug: str, source: str, notes: str = "") -> ReferenceItem:
        """A URL, or a local video file that is copied into the references folder."""
        source = (source or "").strip()
        if not source:
            raise ValidationFailed("Дай линк или път до видео.")
        items = self.scan(slug)
        if re.match(r"^https?://", source, re.I):
            item = ReferenceItem(id=_item_id(source), kind="link", source=source, notes=notes, added_at=_now())
        else:
            path = Path(source).expanduser()
            if not path.is_file() or path.suffix.lower() not in VIDEO_SUFFIXES:
                raise ValidationFailed(f"Няма такъв видео файл: {source}")
            target = self.folder(slug) / path.name
            if path.resolve() != target.resolve():
                shutil.copy2(path, target)
            item = ReferenceItem(id=_item_id(path.name), kind="video", source=path.name, notes=notes, added_at=_now())
        items = [i for i in items if i.id != item.id] + [item]
        self._save(slug, items)
        return item

    def set_notes(self, slug: str, item_id: str, notes: str) -> None:
        items = self.items(slug)
        for item in items:
            if item.id == item_id:
                item.notes = notes
        self._save(slug, items)

    def remove(self, slug: str, item_id: str) -> None:
        folder = self.folder(slug)
        items = self.items(slug)
        # Only ids from the index are used in paths; an id from a URL could otherwise point outside.
        item = next((i for i in items if i.id == item_id), None)
        if item is None:
            raise AtelierError("Няма такава референция.", code="not_found", status_code=404)
        if item.kind == "video":
            (folder / item.source).unlink(missing_ok=True)
        shutil.rmtree(folder / item.id, ignore_errors=True)
        self._save(slug, [i for i in items if i.id != item.id])

    # --- analyses ---

    def analysis(self, slug: str, item_id: str) -> dict[str, Any] | None:
        path = self.folder(slug) / item_id / "analysis.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def write_analysis(self, slug: str, item_id: str, data: dict[str, Any]) -> None:
        path = self.folder(slug) / item_id / "analysis.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def style(self, slug: str) -> StyleNotes | None:
        path = self.store.folder(slug) / "references" / "style.json"
        try:
            return StyleNotes.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    def write_style(self, slug: str, notes: StyleNotes | None) -> None:
        path = self.folder(slug) / "style.json"
        if notes is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(json.dumps(notes.model_dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def payload(self, slug: str) -> dict[str, Any]:
        items = self.scan(slug)
        style = self.style(slug)
        return {
            "folder": str(self.folder(slug)),
            "items": [{**i.model_dump(), "analysis": self.analysis(slug, i.id)} for i in items],
            "style": style.model_dump() if style else None,
            "tools": available_tools(),
        }


# --- turning media into text ---


def available_tools() -> dict[str, bool]:
    import importlib.util

    return {
        "yt_dlp": importlib.util.find_spec("yt_dlp") is not None,
        "faster_whisper": importlib.util.find_spec("faster_whisper") is not None,
        "ffmpeg": shutil.which("ffmpeg") is not None,
    }


def _vtt_text(vtt: str) -> str:
    """Plain words from WebVTT captions; YouTube's auto captions repeat each line, drop repeats."""
    lines: list[str] = []
    for raw in (vtt or "").splitlines():
        line = re.sub(r"<[^>]+>", "", raw).strip()
        if not line or "-->" in line or line.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")):
            continue
        if lines and lines[-1] == line:
            continue
        lines.append(line)
    return " ".join(lines)


_CHANNEL = re.compile(r"^(https?://(?:www\.)?youtube\.com/(?:@[^/?#]+|channel/[^/?#]+|c/[^/?#]+))/?$", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


def channel_videos_url(url: str) -> str:
    """A bare channel link lists its tabs (Videos, Shorts); point it at the uploads instead."""
    match = _CHANNEL.match((url or "").strip())
    return f"{match.group(1)}/videos" if match else url


def ytdlp_fetch(url: str, *, sample_captions: int = 2) -> dict[str, Any]:
    """Metadata, English captions and (for a channel) the latest uploads, without downloading video.
    For a channel, the captions of its first `sample_captions` uploads stand in for its voice."""
    url = channel_videos_url(url)
    try:
        import yt_dlp  # type: ignore
    except ImportError as exc:
        raise ValidationFailed(
            "За линкове е нужен пакетът yt-dlp: .venv\\Scripts\\pip install yt-dlp"
        ) from exc
    import httpx

    options = {"quiet": True, "skip_download": True, "noplaylist": True, "extract_flat": "in_playlist",
               "playlistend": 12, "writesubtitles": True, "writeautomaticsub": True,
               "subtitleslangs": ["en", "en-orig", "en-US"]}
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False) or {}
    if info.get("_type") == "playlist" or info.get("entries"):
        videos = [
            {"title": e.get("title"), "url": e.get("url"), "duration": e.get("duration"), "views": e.get("view_count")}
            for e in (info.get("entries") or [])[:12]
            if isinstance(e, dict) and e.get("url")
        ]
        samples = []
        for video in videos[:sample_captions]:
            try:
                one = ytdlp_fetch(video["url"], sample_captions=0)
            except Exception:  # one unreadable upload should not lose the whole channel
                continue
            if one.get("transcript"):
                samples.append(f"[{video['title']}] {one['transcript'][: TRANSCRIPT_CHARS // max(1, sample_captions)]}")
        return {"title": info.get("title") or info.get("channel"), "channel": info.get("channel") or info.get("uploader"),
                "description": _EMAIL.sub("", info.get("description") or "")[:1500], "videos": videos,
                "transcript": "\n\n".join(samples)}
    transcript = ""
    tracks = {**(info.get("automatic_captions") or {}), **(info.get("subtitles") or {})}
    for lang in ("en", "en-orig", "en-US"):
        vtt = next((t for t in tracks.get(lang) or [] if t.get("ext") == "vtt"), None)
        if vtt and vtt.get("url"):
            transcript = _vtt_text(httpx.get(vtt["url"], timeout=30).text)
            break
    return {"title": info.get("title"), "channel": info.get("channel") or info.get("uploader"),
            "duration": info.get("duration"), "views": info.get("view_count"),
            "description": _EMAIL.sub("", info.get("description") or "")[:1500], "transcript": transcript}


def whisper_transcribe(path: Path) -> str:
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as exc:
        raise ValidationFailed(
            "За текста на локални видеа е нужен faster-whisper: .venv\\Scripts\\pip install faster-whisper"
        ) from exc
    model = WhisperModel("small", device="auto", compute_type="int8")
    segments, _info = model.transcribe(str(path), vad_filter=True)
    return " ".join(s.text.strip() for s in segments)


class ReferenceAnalyzer:
    def __init__(self, ffmpeg: Any, *, fetcher: Fetcher | None = None, transcriber: Transcriber | None = None) -> None:
        self.ffmpeg = ffmpeg
        self.fetcher = fetcher or ytdlp_fetch
        self.transcriber = transcriber or whisper_transcribe

    def cuts(self, path: Path) -> list[float]:
        """Times of hard cuts, from ffmpeg's scene-change score."""
        result = self.ffmpeg.ffmpeg(
            ["-hide_banner", "-i", str(path), "-filter:v", "select='gt(scene,0.35)',showinfo", "-an", "-f", "null", "-"],
            timeout=1800,
        )
        text = (result.stderr or "") + (result.stdout or "")
        return [float(t) for t in re.findall(r"pts_time:([0-9.]+)", text)]

    def frames(self, path: Path, out: Path, duration: float, count: int = 6) -> list[str]:
        out.mkdir(parents=True, exist_ok=True)
        names = []
        for index in range(count):
            at = duration * (index + 0.5) / count if duration else index
            name = f"frame{index + 1:02d}.jpg"
            self.ffmpeg.ffmpeg(["-ss", f"{at:.2f}", "-i", str(path), "-frames:v", "1", "-vf", "scale=480:-2",
                                str(out / name)], timeout=120)
            names.append(name)
        return names

    def analyze_video(self, path: Path, out: Path) -> dict[str, Any]:
        duration = self.ffmpeg.probe_duration(path)
        cuts = self.cuts(path)
        frames = self.frames(path, out / "frames", duration)
        warnings = []
        try:
            transcript = self.transcriber(path)
        except ValidationFailed as exc:
            transcript = ""
            warnings.append(exc.message)
        return {"kind": "video", "transcript": transcript[:TRANSCRIPT_CHARS], "frames": frames,
                "metrics": reference_metrics(transcript, duration, cuts), "warnings": warnings}

    def analyze_link(self, url: str) -> dict[str, Any]:
        data = self.fetcher(url)
        transcript = str(data.get("transcript") or "")
        duration = float(data.get("duration") or 0)
        result = {"kind": "link", "title": data.get("title"), "channel": data.get("channel"),
                  "description": data.get("description") or "", "transcript": transcript[:TRANSCRIPT_CHARS],
                  "videos": data.get("videos") or [], "metrics": reference_metrics(transcript, duration, []),
                  "warnings": []}
        if not transcript and not result["videos"]:
            result["warnings"].append("Няма субтитри за това видео; анализът е само по заглавие и описание.")
        return result


def describe_for_prompt(item: ReferenceItem, analysis: dict[str, Any]) -> str:
    """One reference as text for the style stage."""
    m = analysis.get("metrics") or {}
    lines = [f"Reference {item.id} ({item.kind}): {analysis.get('title') or item.source}"]
    if item.notes:
        lines.append(f"What the producer likes about it: {item.notes}")
    if analysis.get("channel"):
        lines.append(f"Channel: {analysis['channel']}")
    if m.get("duration_seconds"):
        lines.append(
            f"Length {m['duration_seconds']}s, {m.get('words_per_minute') or '?'} words/min, "
            f"{m.get('shots') or '?'} shots (avg {m.get('avg_shot_seconds') or '?'}s)"
        )
    if analysis.get("videos"):
        lines.append("Recent uploads: " + "; ".join(
            f"{v.get('title')} ({v.get('duration') or '?'}s)" for v in analysis["videos"][:12]
        ))
    if analysis.get("description"):
        lines.append(f"Description: {analysis['description'][:600]}")
    if analysis.get("transcript"):
        lines.append(f"Transcript (excerpt): {analysis['transcript'][:3000]}")
    return "\n".join(lines)


def reference_error(message: str) -> AtelierError:
    return AtelierError(message, code="reference", status_code=400)
