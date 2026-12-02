"""Assemble the clip: one segment per shot, cut on the bar grid by frame count, the song as the only sound."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from app.errors import ValidationFailed
from app.ffmpeg_util import Ffmpeg
from app.musicvideo.analysis import SongAnalysis
from app.musicvideo.shots import Shot

SIZES = {"16:9": (1280, 720), "9:16": (720, 1280)}
SIZES_HD = {"16:9": (1920, 1080), "9:16": (1080, 1920)}
FPS = 30
_ENCODE = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-an"]


@dataclass
class Segment:
    shot: Shot
    frames: int
    source: Path
    is_video: bool


def frame_plan(shots: list[Shot], fps: int = FPS) -> list[int]:
    """Frames per shot from cumulative times, so rounding never drifts away from the song."""
    edges = [round(s.start * fps) for s in shots] + [round(shots[-1].end * fps)]
    return [max(1, b - a) for a, b in zip(edges, edges[1:])]


def _kenburns(index: int, frames: int, width: int, height: int, strong: bool) -> str:
    amount = 0.16 if strong else 0.09
    move = index % 4
    if move == 0:
        z, x, y = f"1+{amount}*on/{frames}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif move == 1:
        z, x, y = f"{1 + amount}-{amount}*on/{frames}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif move == 2:
        z, x, y = f"{1 + amount}", f"(iw-iw/zoom)*on/{frames}", "ih/2-(ih/zoom/2)"
    else:
        z, x, y = f"{1 + amount}", f"(iw-iw/zoom)*(1-on/{frames})", "ih/2-(ih/zoom/2)"
    big_w, big_h = width * 2, height * 2  # zoompan on an upscaled frame does not jitter
    return (f"scale={big_w}:{big_h}:force_original_aspect_ratio=increase,crop={big_w}:{big_h},"
            f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={width}x{height}:fps={FPS}")


def _fades(index: int, count: int, frames: int) -> str:
    parts = []
    if index == 0:
        parts.append(f"fade=t=in:st=0:d={min(0.6, frames / FPS / 2):.2f}")
    if index == count - 1:
        length = min(1.5, frames / FPS / 2)
        parts.append(f"fade=t=out:st={frames / FPS - length:.2f}:d={length:.2f}")
    return ("," + ",".join(parts)) if parts else ""


def render_segment(ffmpeg: Ffmpeg, seg: Segment, index: int, count: int, dest: Path, width: int, height: int) -> None:
    fades = _fades(index, count, seg.frames)
    if seg.is_video:
        clip_seconds = ffmpeg.probe_duration(seg.source) or seg.shot.video_seconds
        need = seg.frames / FPS
        stretch = min(1.25, need / clip_seconds) if clip_seconds and need > clip_seconds else 1.0
        vf = (f"setpts={stretch:.4f}*PTS,scale={width}:{height}:force_original_aspect_ratio=increase,"
              f"crop={width}:{height},fps={FPS},tpad=stop_mode=clone:stop_duration=30,setsar=1{fades}")
        args = ["-i", str(seg.source), "-vf", vf]
    else:
        strong = seg.shot.kind == "chorus"
        vf = _kenburns(index, seg.frames, width, height, strong) + f",setsar=1{fades}"
        args = ["-i", str(seg.source), "-vf", vf]
    ffmpeg.ffmpeg([*args, "-frames:v", str(seg.frames), "-r", str(FPS), *_ENCODE, str(dest)], timeout=900)


def _ass_time(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


LYRIC_LEAD = 0.25  # a line appears this much before it is sung, so the eye is there in time
LYRIC_HOLD = 1.2   # longest a line stays after it is sung when the next one is far away


def lyric_display_windows(lines: list) -> list[tuple[float, float, Any]]:
    """(show, hide, line) per line: shown LYRIC_LEAD s early, kept until the next line takes over,
    or LYRIC_HOLD s after it ends across an instrumental gap. Lines never overlap."""
    ordered = sorted((l for l in lines if l.text.strip()), key=lambda l: l.start)
    spans = []
    for index, line in enumerate(ordered):
        show = max(0.0, line.start - LYRIC_LEAD)
        hide = line.end + LYRIC_HOLD
        if index + 1 < len(ordered):
            hide = min(hide, max(0.0, ordered[index + 1].start - LYRIC_LEAD))
        if hide - show >= 0.15:
            spans.append((round(show, 3), round(hide, 3), line))
    return spans


def lyric_display_spans(lines: list) -> list[tuple[float, float, str]]:
    return [(show, hide, line.text.strip()) for show, hide, line in lyric_display_windows(lines)]


def write_lyrics_ass(analysis: SongAnalysis, dest: Path, width: int, height: int) -> Path | None:
    lines = [l for s in analysis.sections for l in s.lines]
    if not lines:
        return None
    portrait = height > width
    size = int(height * (0.040 if portrait else 0.058))
    margin = int(height * (0.16 if portrait else 0.07))
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 0\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Lyric,Arial,{size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,1,0,0,0,100,100,0,0,1,"
        f"{max(2, size // 14)},1,2,60,60,{margin},204\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events = []
    for start, end, text in lyric_display_spans(lines):
        text = text.replace("{", "(").replace("}", ")")
        events.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Lyric,,0,0,0,,"
                      f"{{\\fad(90,120)}}{text}")
    dest.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return dest


def render_clip(
    ffmpeg: Ffmpeg,
    *,
    shots: list[Shot],
    sources: dict[str, tuple[Path, bool]],
    audio: Path,
    analysis: SongAnalysis,
    work_dir: Path,
    dest: Path,
    aspect: str = "16:9",
    hd: bool = False,
    lyrics_on_screen: bool = False,
    progress: Callable[[int, str], None] | None = None,
) -> dict:
    ffmpeg.require()
    width, height = (SIZES_HD if hd else SIZES).get(aspect, SIZES["16:9"])
    work_dir.mkdir(parents=True, exist_ok=True)
    frames = frame_plan(shots)
    segments: list[Path] = []
    for index, (shot, count) in enumerate(zip(shots, frames)):
        if shot.id not in sources:
            raise ValidationFailed(f"Shot {shot.id} has no picture.")
        source, is_video = sources[shot.id]
        out = work_dir / f"seg_{index:03d}.mp4"
        render_segment(ffmpeg, Segment(shot, count, source, is_video), index, len(shots), out, width, height)
        segments.append(out)
        if progress:
            progress(int(10 + 75 * (index + 1) / len(shots)), f"монтаж {index + 1}/{len(shots)}")
    listing = work_dir / "segments.txt"
    listing.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in segments), encoding="utf-8")
    silent = work_dir / "video.mp4"
    ffmpeg.ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(silent)], timeout=900)
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = sum(frames) / FPS
    args = ["-i", str(silent), "-i", str(audio), "-map", "0:v:0", "-map", "1:a:0"]
    subs = write_lyrics_ass(analysis, work_dir / "lyrics.ass", width, height) if lyrics_on_screen else None
    if subs:
        filter_path = subs.resolve().as_posix().replace(":", "\\:")
        args += ["-vf", f"subtitles='{filter_path}'", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                 "-pix_fmt", "yuv420p"]
    else:
        args += ["-c:v", "copy"]
    args += ["-c:a", "aac", "-b:a", "256k", "-t", f"{total:.3f}", "-movflags", "+faststart", str(dest)]
    if progress:
        progress(90, "добавям песента")
    ffmpeg.ffmpeg(args, timeout=1800)
    return {"path": str(dest), "width": width, "height": height, "fps": FPS, "frames": sum(frames),
            "seconds": round(total, 3), "lyrics_on_screen": bool(subs)}


def sync_report(shots: list[Shot], analysis: SongAnalysis, fps: int = FPS) -> dict:
    """How far each cut sits from its bar line (frame rounding only) and how sure the lyric times are."""
    frames = frame_plan(shots, fps)
    cursor = 0
    offsets = []
    for shot, count in zip(shots, frames):
        bar_time = analysis.bars[shot.bar_start] if shot.bar_start < len(analysis.bars) else shot.start
        offsets.append(abs(cursor / fps - (0.0 if shot.id == shots[0].id else bar_time)) * 1000)
        cursor += count
    lines = [l for s in analysis.sections for l in s.lines]
    heard = [l for l in lines if l.confidence > 0]
    return {
        "cuts": len(shots),
        "max_cut_offset_ms": round(max(offsets) if offsets else 0.0, 1),
        "mean_cut_offset_ms": round(sum(offsets) / len(offsets), 1) if offsets else 0.0,
        "video_seconds": round(sum(frames) / fps, 3),
        "song_seconds": round(analysis.duration, 3),
        "drift_ms": round(abs(sum(frames) / fps - analysis.duration) * 1000, 1),
        "lyric_source": analysis.lyric_source,
        "lines": len(lines),
        "lines_heard": len(heard),
        "uncertain_lines": [l.text for l in lines if l.confidence < 0.4],
        "warnings": analysis.warnings,
    }
