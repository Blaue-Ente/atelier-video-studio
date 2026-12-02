"""Ready-to-publish folders: Видеа\\Atelier\\<project>\\Епизод 01 - <title>\\ with everything a channel upload needs.

Per episode: the 16:9 video, a 9:16 vertical, a 1280x720 thumbnail, публикуване.txt (title, description,
chapters, tags), subtitles (.srt), the music file, and източници и лицензи.txt. Music-video clips get the same
under Видеа\\Atelier\\Клипове\\. Everything here runs on the CPU (ffmpeg); nothing needs the graphics card.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from app.errors import ValidationFailed
from app.folder import open_folder

TTS_LICENSES = {
    "kokoro": "Kokoro-82M, тегла Apache-2.0: позволена търговска употреба",
    "piper": "Piper, гласът en_US-bryce е public domain",
    "elevenlabs": "ElevenLabs: търговската употреба зависи от абонамента",
    "vibevoice": "VibeVoice: лиценз само за изследвания, НЕ за публикуване",
}
FONT = Path("C:/Windows/Fonts/arialbd.ttf")
VIDEO_SOURCES = {"visualizer": "визуализация", "loop": "сцена в цикъл"}  # finished videos MeloForge sends
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def safe_name(text: str, limit: int = 80) -> str:
    cleaned = _UNSAFE.sub(" ", text or "").strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return (cleaned[:limit].rstrip(" .") or "без заглавие")


def stamp(seconds: float) -> str:
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def chapters(items: list[tuple[float, str]], total: float) -> list[tuple[float, str]]:
    """YouTube chapters: start at 0:00, at least 3, each at least 10 s. Short parts join the next."""
    merged: list[tuple[float, str]] = []
    for start, title in sorted(items):
        if merged and start - merged[-1][0] < 10:
            continue
        merged.append((start, title))
    if merged:
        merged[0] = (0.0, merged[0][1])
    while len(merged) > 1 and total - merged[-1][0] < 10:
        merged.pop()
    return merged if len(merged) >= 3 else []


def srt_from_lines(lines: list[tuple[float, float, str]]) -> str:
    def ts(t: float) -> str:
        t = max(0.0, t)
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3_600_000)
        m, ms = divmod(ms, 60_000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    out = []
    for i, (start, end, text) in enumerate(lines, 1):
        out.append(f"{i}\n{ts(start)} --> {ts(max(end, start + 0.5))}\n{text}\n")
    return "\n".join(out)


def tags_for(*texts: str, extra: list[str] | None = None, limit: int = 15) -> list[str]:
    tags: list[str] = []
    for item in (extra or []):
        if item and item.lower() not in {t.lower() for t in tags}:
            tags.append(item)
    for text in texts:
        for word in re.findall(r"[\w'-]{4,}", text or "", flags=re.UNICODE):
            if word.lower() not in {t.lower() for t in tags} and not word.isdigit():
                tags.append(word.lower())
            if len(tags) >= limit:
                return tags
    return tags[:limit]


SHORT_MAX = 59.0      # YouTube Shorts and Reels: under a minute stays a Short everywhere
SHORT_TARGET = 30.0   # a short grows over the next sections until it is about this long ...
SHORT_GROW = 45.0     # ... but taking in another section never makes it longer than this
SHORT_MIN = 12.0
TIKTOK_MAX = 600.0    # TikTok uploads: at most 10 minutes
SECTION_NAMES = {"intro": "Интро", "verse": "Куплет", "prechorus": "Преди припева", "chorus": "Припев",
                 "bridge": "Бридж", "outro": "Финал", "instrumental": "Инструментал"}
_SHORT_PRIORITY = {"chorus": 0, "bridge": 1, "prechorus": 2, "verse": 3, "outro": 4, "instrumental": 5, "intro": 6}


def short_windows(sections: list[dict[str, Any]], duration: float, count: int = 3) -> list[dict[str, Any]]:
    """Up to `count` non-overlapping parts of the song for Shorts: the chorus first (the hook), then a
    later chorus, the bridge, a verse. Each starts at a section, grows over the following sections to
    about SHORT_TARGET seconds (SHORT_GROW at most, SHORT_MAX for one long section). A song without sections is cut evenly."""
    duration = float(duration or 0)
    if duration < SHORT_MIN:
        return []
    ordered = sorted((s for s in sections or [] if float(s.get("end", 0)) > float(s.get("start", 0))),
                     key=lambda s: float(s["start"]))
    candidates: list[dict[str, Any]] = []
    for index, section in enumerate(ordered):
        start = max(0.0, float(section["start"]) - 0.3)
        end = float(section["end"])
        for nxt in ordered[index + 1:]:
            if end - start >= SHORT_TARGET or float(nxt["end"]) - start > SHORT_GROW:
                break
            end = float(nxt["end"])
        # A section near the end of the song cannot grow forward: take in the build-up before it instead.
        for prev in reversed(ordered[:index]):
            if end - start >= SHORT_TARGET or end - float(prev["start"]) > SHORT_GROW:
                break
            start = max(0.0, float(prev["start"]) - 0.3)
        end = min(end, start + SHORT_MAX, duration)
        if end - start < SHORT_MIN:
            continue
        kind = section.get("kind") or ""
        candidates.append({"start": round(start, 2), "end": round(end, 2), "kind": kind,
                           "label": SECTION_NAMES.get(kind, section.get("tag") or "Откъс"),
                           "rank": (_SHORT_PRIORITY.get(kind, 7), index)})
    if not candidates:
        length = min(SHORT_TARGET, duration)
        step = max(length, (duration - length) / max(1, count - 1)) if count > 1 else duration
        candidates = [{"start": round(i * step, 2), "end": round(min(duration, i * step + length), 2), "kind": "",
                       "label": "Откъс", "rank": (0, i)} for i in range(count) if i * step + SHORT_MIN <= duration]
    # Variety first: the chorus, then a kind not used yet (bridge, verse ...), repeats only when nothing else fits.
    picked: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    pool = list(candidates)
    while pool and len(picked) < count:
        cand = min(pool, key=lambda c: (seen.get(c["kind"], 0), c["rank"]))
        pool.remove(cand)
        if any(cand["start"] < p["end"] - 1 and p["start"] < cand["end"] - 1 for p in picked):
            continue
        picked.append(cand)
        seen[cand["kind"]] = seen.get(cand["kind"], 0) + 1
    return [{k: v for k, v in item.items() if k != "rank"} for item in picked]


class Publisher:
    def __init__(self, runtime: Any) -> None:
        self.rt = runtime

    # ------------------------------------------------------------ places
    def root(self) -> Path:
        configured = str(getattr(self.rt.settings.current, "publish_dir", "") or "").strip()             or os.environ.get("ATELIER_PUBLISH_DIR", "").strip()
        return Path(configured).expanduser() if configured else Path.home() / "Videos" / "Atelier"

    def episode_info(self, project) -> dict[str, Any]:
        """Which series and episode a Montage project is: <slug>-eNN, <slug>-pilot, or a standalone project."""
        extra = project.extra or {}
        match = re.fullmatch(r"(.+)-(e(\d{2,3})|pilot)", project.name)
        series = outline_ep = None
        if match and self.rt.series.exists(match.group(1)):
            series = self.rt.series.load(match.group(1))
            number = int(match.group(3)) if match.group(3) else 0
            outline = self.rt.series.read_outline(series.slug)
            outline_ep = next((e for e in (outline.episodes if outline else []) if e.number == number), None)
            group = series.title
            title = extra.get("youtube_title") or (outline_ep.title if outline_ep and outline_ep.title else "") \
                or (f"Пилот" if number == 0 else f"Епизод {number}")
        else:
            number = 1
            group = str(extra.get("youtube_title") or project.name)
            title = group
        label = "Пилот" if number == 0 else f"Епизод {number:02d}"
        return {"series": series, "outline": outline_ep, "number": number, "group": group, "title": str(title),
                "folder": self.root() / safe_name(group) / f"{label} - {safe_name(str(title))}"}

    def folder_for(self, name: str) -> Path:
        return self.episode_info(self.rt.montage.store.load(name))["folder"]

    def clip_folder(self, data: dict[str, Any]) -> Path:
        from app.musicvideo.service import MODE_LABEL

        options = data["options"]
        mode = options.get("label") or MODE_LABEL.get(options.get("mode_used") or options.get("mode"), "клип")
        stamp_part = data["name"].rsplit("-", 2)[-2:] if re.search(r"-\d{8}-\d{6}$", data["name"]) else [data["name"][-20:]]
        # <root>\<song>\<one folder per clip>: everything made for a song sits together.
        return self.root() / safe_name(data["title"]) / f"Клип {mode} {'-'.join(stamp_part)}"

    # ------------------------------------------------------------ ffmpeg helpers (CPU only)
    def _ff(self, args: list[str], timeout: float = 1800) -> None:
        self.rt.ffmpeg.ffmpeg(args, timeout=timeout)

    def _vertical_from(self, src: Path, dest: Path) -> None:
        """9:16 from a 16:9 video: the picture centred over a blurred, filled copy of itself."""
        vf = ("[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=24:4,eq=brightness=-0.08[bg];"
              "[0:v]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]")
        self._ff(["-i", str(src), "-filter_complex", vf, "-map", "[v]", "-map", "0:a?", "-c:v", "libx264",
                  "-preset", "veryfast", "-crf", "21", "-c:a", "copy", "-movflags", "+faststart", str(dest)])

    def _vertical_cut(self, src: Path, dest: Path, *, start: float, length: float, portrait: bool,
                      lyrics: list[tuple[float, float, str]] | None) -> None:
        """A 9:16 piece of `src` from `start`, `length` seconds long, with soft fades and, when given,
        the song text burned in (times relative to the whole song)."""
        from types import SimpleNamespace

        from app.musicvideo.render import write_lyrics_ass

        subs = ""
        ass = dest.with_suffix(".ass")
        if lyrics:
            shifted = [SimpleNamespace(text=t, start=a - start, end=b - start)
                       for a, b, t in lyrics if b > start and a < start + length]
            analysis = SimpleNamespace(sections=[SimpleNamespace(lines=shifted)])
            if shifted and write_lyrics_ass(analysis, ass, 1080, 1920):
                subs = ",subtitles='" + ass.resolve().as_posix().replace(":", "\\:") + "'"
        fade_out = max(0.0, length - 0.6)
        fades = f",fade=t=in:st=0:d=0.3,fade=t=out:st={fade_out:.2f}:d=0.6"
        if portrait:
            vf = f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,format=yuv420p{subs}{fades}[v]"
        else:
            vf = ("[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=24:4,eq=brightness=-0.08[bg];"
                  f"[0:v]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p{subs}{fades}[v]")
        afade = f"afade=t=in:st=0:d=0.3,afade=t=out:st={max(0.0, length - 1.0):.2f}:d=1"
        try:
            self._ff(["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(src), "-filter_complex", vf,
                      "-map", "[v]", "-map", "0:a?", "-af", afade, "-c:v", "libx264", "-preset", "veryfast",
                      "-crf", "20", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(dest)])
        finally:
            ass.unlink(missing_ok=True)

    def _thumbnail(self, dest: Path, title: str, *, image: Path | None, video: Path | None, at: float) -> None:
        work = dest.parent / "_title.txt"
        work.write_text(title, encoding="utf-8")
        text_file = work.resolve().as_posix().replace(":", "\\:")
        font = FONT.as_posix().replace(":", "\\:")
        base = "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720"
        size = 64 if len(title) <= 28 else 52 if len(title) <= 42 else 42
        draw = (f",drawbox=x=0:y=ih-200:w=iw:h=200:color=black@0.55:t=fill,"
                f"drawtext=textfile='{text_file}':fontfile='{font}':fontsize={size}:fontcolor=white:"
                f"x=(w-text_w)/2:y=h-130-text_h/2:borderw=3:bordercolor=black@0.8") if FONT.is_file() else ""
        try:
            if image and image.is_file():
                args = ["-i", str(image)]
            elif video and video.is_file():
                args = ["-ss", f"{max(0.0, at):.2f}", "-i", str(video)]
            else:
                raise ValidationFailed("No picture for a thumbnail.")
            self._ff([*args, "-frames:v", "1", "-vf", base + draw, "-q:v", "2", str(dest)], timeout=120)
        finally:
            work.unlink(missing_ok=True)

    # ------------------------------------------------------------ Montage episodes
    def publish(self, name: str, *, vertical: bool = True, progress: Callable[[int, str], None] | None = None) -> dict[str, Any]:
        montage = self.rt.montage
        project = montage.store.load(name)
        final = Path(project.last_render_path or "")
        if not final.is_file() or final.name == "preview.mp4":
            raise ValidationFailed(f"„{name}“ няма готово видео. Първо направи финалния монтаж.")
        info = self.episode_info(project)
        folder: Path = info["folder"]
        folder.mkdir(parents=True, exist_ok=True)
        title = info["title"]
        base = safe_name(title)
        files: dict[str, str] = {}

        horizontal = folder / f"{base} 16x9.mp4"
        shutil.copy2(final, horizontal)
        files["video_16x9"] = horizontal.name
        if vertical:
            vertical_dest = folder / f"{base} 9x16.mp4"
            if progress:
                progress(92, "вертикално видео 9:16")
            try:
                if (project.aspect or "16:9") == "9:16":
                    shutil.copy2(final, vertical_dest)
                else:
                    shorts, _plan = montage.renderer.render(project, shorts=True)
                    shutil.copy2(shorts, vertical_dest)
            except Exception:
                # A project the renderer cannot reframe still gets a vertical: the frame over a blurred fill.
                self._vertical_from(final, vertical_dest)
            files["video_9x16"] = vertical_dest.name

        duration = self.rt.ffmpeg.probe_duration(final)
        first_image = self._first_image(project)
        thumb = folder / "миниатюра.jpg"
        self._thumbnail(thumb, title, image=first_image, video=final, at=min(5.0, duration * 0.1))
        files["thumbnail"] = thumb.name

        srt = folder / f"{base}.srt"
        if project.srt_path and Path(project.srt_path).is_file():
            shutil.copy2(project.srt_path, srt)
            files["subtitles"] = srt.name
        else:
            lines = self._scene_lines(project)
            if lines:
                srt.write_text(srt_from_lines(lines), encoding="utf-8")
                files["subtitles"] = srt.name

        music = self._music(project)
        if music and Path(music["path"]).is_file():
            music_dir = folder / "музика"
            music_dir.mkdir(exist_ok=True)
            shutil.copy2(music["path"], music_dir / Path(music["path"]).name)
            files["music"] = f"музика/{Path(music['path']).name}"

        (folder / "публикуване.txt").write_text(self._episode_text(project, info, duration), encoding="utf-8")
        (folder / "източници и лицензи.txt").write_text(self._episode_sources(project, music), encoding="utf-8")
        files["publish_text"] = "публикуване.txt"
        files["sources"] = "източници и лицензи.txt"
        manifest = {"project": name, "kind": "episode", "title": title, "group": info["group"],
                    "number": info["number"], "folder": str(folder), "files": files, "duration": round(duration, 2)}
        (folder / "publish.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        extra = dict(project.extra or {})
        extra["publish_folder"] = str(folder)
        project.extra = extra
        montage.store.save(project)
        return manifest

    def _first_image(self, project) -> Path | None:
        from app.beats import flatten_beats

        ids = [b.asset_id for b in flatten_beats(project.scenes) if b.asset_id]
        ids += [a for s in project.scenes for a in (s.asset_ids or [])]
        for asset_id in ids:
            try:
                asset = self.rt.gallery.get(asset_id)
            except Exception:
                continue
            if asset.kind == "image" and Path(asset.path).is_file():
                return Path(asset.path)
        return None

    @staticmethod
    def _scene_times(project) -> list[tuple[float, float, Any]]:
        out, cursor = [], 0.0
        for scene in project.scenes:
            length = float(scene.duration or 0)
            out.append((cursor, cursor + length, scene))
            cursor += length
        return out

    def _scene_lines(self, project) -> list[tuple[float, float, str]]:
        lines = []
        for start, end, scene in self._scene_times(project):
            text = re.sub(r"\s+", " ", scene.text or "").strip()
            if not text or end <= start:
                continue
            sentences = [s for s in re.split(r"(?<=[.!?…])\s+", text) if s]
            total = sum(len(s) for s in sentences) or 1
            cursor = start
            for sentence in sentences:
                length = (end - start) * len(sentence) / total
                lines.append((cursor, cursor + length, sentence))
                cursor += length
        return lines

    def _music(self, project) -> dict[str, Any] | None:
        if not project.music_asset_id:
            return None
        try:
            asset = self.rt.gallery.get(project.music_asset_id)
        except Exception:
            return None
        return {"path": asset.path, "title": asset.title, "provider": asset.provider, "model": asset.model,
                "source": asset.source, "license": (asset.extra or {}).get("license")}

    def _episode_text(self, project, info: dict[str, Any], duration: float) -> str:
        extra = project.extra or {}
        series, outline = info["series"], info["outline"]
        title = info["title"]
        full_title = f"{info['group']} – {title}" if series and info["group"] not in title else title
        description = str(extra.get("youtube_description") or "").strip()
        if not description:
            parts = [outline.logline if outline and outline.logline else "", series.idea if series else ""]
            description = "\n\n".join(p.strip() for p in parts if p and p.strip())
        items = []
        for start, _end, scene in self._scene_times(project):
            if scene.id == "s00-hook":
                continue
            items.append((start, scene.title or "Сцена"))
        marks = chapters(items, duration)
        tags = tags_for(title, info["group"], description,
                        extra=[info["group"], series.format_id.replace("-", " ") if series else ""])
        lines = [f"ЗАГЛАВИЕ\n{full_title[:100]}\n", "ОПИСАНИЕ", description or "(добави описание)", ""]
        if marks:
            lines += ["Раздели:"] + [f"{stamp(t)} {name}" for t, name in marks] + [""]
        lines += ["ТАГОВЕ", ", ".join(tags), ""]
        if not marks:
            lines += ["РАЗДЕЛИ", "Няма: YouTube иска поне 3 раздела по 10+ секунди.", ""]
        lines += ["ВАЖНО ПРИ КАЧВАНЕ",
                  "- В YouTube Studio отбележи „Променено или синтетично съдържание“: картините и гласът са направени с AI.",
                  "- Миниатюра: миниатюра.jpg (1280x720). Субтитри: файлът .srt.",
                  f"- Дължина: {stamp(duration)}"]
        return "\n".join(lines).strip() + "\n"

    def _models_used(self, asset_ids: list[str]) -> dict[tuple[str, str, str], int]:
        used: dict[tuple[str, str, str], int] = {}
        for asset_id in asset_ids:
            try:
                asset = self.rt.gallery.get(asset_id)
            except Exception:
                continue
            key = (asset.kind, asset.provider or "?", asset.model or "?")
            used[key] = used.get(key, 0) + 1
        return used

    def _episode_sources(self, project, music: dict[str, Any] | None) -> str:
        from app.beats import flatten_beats

        ids = [b.asset_id for b in flatten_beats(project.scenes) if b.asset_id]
        ids += [a for s in project.scenes for a in (s.asset_ids or [])]
        lines = ["ИЗТОЧНИЦИ И ЛИЦЕНЗИ", ""]
        engine = (project.engine or "").lower()
        lines += ["Глас (разказвач)", f"- {project.engine} / {project.voice}: "
                  f"{TTS_LICENSES.get(engine, 'проверете лиценза на гласовия модел')}", ""]
        lines.append("Музика")
        if music:
            lic = music.get("license") or "лицензът не е записан в галерията – проверете източника"
            lines.append(f"- {music['title'] or Path(music['path']).name} ({music['source']}, {music['provider'] or 'файл'}): {lic}")
        else:
            lines.append("- Фон „bed_tension_low“ от Atelier: синтезиран звук, CC0 (public domain)")
        lines += ["- Звукови ефекти от Atelier: синтезирани, CC0 (public domain)", "", "Картини и видео (AI)"]
        for (kind, provider, model), count in sorted(self._models_used(ids).items()):
            lines.append(f"- {count} × {kind}: {model} ({provider}). Генерирано с AI; важат условията на доставчика/модела.")
        if len(lines) and lines[-1] == "Картини и видео (AI)":
            lines.append("- няма записани кадри")
        lines += ["", "Бележка: при качване отбележи съдържанието като синтетично (AI)."]
        return "\n".join(lines) + "\n"

    # ------------------------------------------------------------ music-video clips
    def publish_clip(self, name: str, *, vertical: bool = True, social: bool = True,
                     progress: Callable[[int, str], None] | None = None) -> dict[str, Any]:
        service = self.rt.musicvideo
        data = service.load(name)
        video = Path(str((data.get("outputs") or {}).get("video") or ""))
        if data.get("status") != "done" or not video.is_file():
            raise ValidationFailed(f"Клипът „{name}“ още не е готов.")
        stored = data
        if data.get("lyric_shift") and data.get("analysis"):  # the user's text timing fix reaches subtitles and Shorts
            data = {**data, "analysis": service.effective_analysis(data).to_dict()}
        manifest = self._clip_files(data, video, vertical=vertical, social=social, progress=progress,
                                    head={"project": name, "kind": "clip"})
        stored["outputs"] = {**(stored.get("outputs") or {}), "publish_folder": manifest["folder"]}
        service.save(stored)  # the stored analysis keeps the times as heard; the fix stays in lyric_shift
        return manifest

    def publish_video(self, videos: dict[str, str], song_dir: str, *, source: str, lyrics_on_screen: bool = False,
                      video_model: str = "", social: bool = True,
                      progress: Callable[[int, str], None] | None = None) -> dict[str, Any]:
        """The same publish folder for a finished video made elsewhere (MeloForge's visualizer or AI-scene loop):
        the MP4s plus the song package they were made from. The song's parts and lines come from the package's
        sung timing; without it there are no subtitles (a guess would be wrong on screen)."""
        import time

        from app.musicvideo.analysis import analyse
        from app.musicvideo.package import load_package

        if source not in VIDEO_SOURCES:
            raise ValidationFailed(f"Unknown video source: {source}")
        wide = Path(str(videos.get("16x9") or ""))
        tall = Path(str(videos["9x16"])) if videos.get("9x16") else None
        for path in (wide, tall):
            if path is not None and (not path.is_file() or path.suffix.lower() != ".mp4"):
                raise ValidationFailed(f"Видеото не е намерено: {path}")
        package = load_package(song_dir)
        if progress:
            progress(2, "чета песента")
        try:
            analysis = analyse(package, ffmpeg_binary=self.rt.ffmpeg.binary).to_dict()
        except Exception:  # too short or unreadable: publish without parts and lines
            analysis = {"duration": self.rt.ffmpeg.probe_duration(wide), "sections": [], "lyric_source": "estimate"}
        if analysis.get("lyric_source") == "estimate":
            for section in analysis.get("sections") or []:
                section["lines"] = []
        data = {"name": f"{safe_name(package.title, 40)}-{time.strftime('%Y%m%d-%H%M%S')}", "title": package.title,
                "status": "done",
                "options": {"aspect": "16:9", "mode": source, "label": VIDEO_SOURCES[source],
                            "lyrics_on_screen": lyrics_on_screen, "video_model": video_model},
                "song": package.to_dict(), "analysis": analysis, "shots": [], "script": None}
        return self._clip_files(data, wide, vertical=True, social=social, progress=progress, tall=tall,
                                head={"project": None, "kind": "video", "source": source})

    def _clip_files(self, data: dict[str, Any], video: Path, *, vertical: bool, social: bool,
                    progress: Callable[[int, str], None] | None, head: dict[str, Any],
                    tall: Path | None = None) -> dict[str, Any]:
        def step(pct: int, stage: str) -> None:
            if progress:
                progress(pct, stage)

        folder = self.clip_folder(data)
        folder.mkdir(parents=True, exist_ok=True)
        title = data["title"]
        base = safe_name(title)
        files: dict[str, str] = {}
        aspect = data["options"]["aspect"]
        step(5, "копирам видеото")
        own = folder / f"{base} {aspect.replace(':', 'x')}.mp4"
        shutil.copy2(video, own)
        files["video_" + aspect.replace(":", "x")] = own.name
        if tall is not None:  # a 9:16 made for the screen beats a crop of the 16:9
            shutil.copy2(tall, folder / f"{base} 9x16.mp4")
            files["video_9x16"] = f"{base} 9x16.mp4"
        elif vertical and aspect == "16:9":
            step(10, "правя 9:16")
            vertical_dest = folder / f"{base} 9x16.mp4"
            self._vertical_from(video, vertical_dest)
            files["video_9x16"] = vertical_dest.name
        analysis = data.get("analysis") or {}
        duration = float(analysis.get("duration") or self.rt.ffmpeg.probe_duration(video))
        chorus = next((s for s in analysis.get("sections") or [] if s.get("kind") == "chorus"), None)
        shots = data.get("shots") or []
        thumb_shot = next((s for s in shots if s.get("kind") == "chorus" and s.get("asset_id")), None) or \
            next((s for s in shots if s.get("asset_id")), None)
        image = None
        if thumb_shot:
            try:
                image = Path(self.rt.gallery.get(thumb_shot["asset_id"]).path)
            except Exception:
                image = None
        step(30, "миниатюра")
        thumb = folder / "миниатюра.jpg"
        self._thumbnail(thumb, title, image=image, video=video, at=float(chorus["start"]) + 1 if chorus else duration * 0.3)
        files["thumbnail"] = thumb.name
        lyric_lines = [(float(l["start"]), float(l["end"]), l["text"]) for s in analysis.get("sections") or []
                       for l in s.get("lines") or []]
        if lyric_lines:
            srt = folder / f"{base}.srt"
            srt.write_text(srt_from_lines(lyric_lines), encoding="utf-8")
            files["subtitles"] = srt.name
        song = data.get("song") or {}
        music_dir = folder / "музика"
        music_dir.mkdir(exist_ok=True)
        for key in ("audio",):
            src = Path(str(song.get(key) or ""))
            if src.is_file():
                shutil.copy2(src, music_dir / f"{base}{src.suffix}")
                files["music"] = f"музика/{base}{src.suffix}"
        (folder / "публикуване.txt").write_text(self._clip_text(data, duration), encoding="utf-8")
        sources = self._video_sources(data) if head["kind"] == "video" else self._clip_sources(data)
        (folder / "източници и лицензи.txt").write_text(sources, encoding="utf-8")
        files["publish_text"] = "публикуване.txt"
        files["sources"] = "източници и лицензи.txt"
        warnings: list[str] = []
        if social:
            self._clip_social(data, tall or video, folder, duration, lyric_lines, files, warnings,
                              portrait=tall is not None or aspect == "9:16", step=step)
        manifest = {**head, "title": title, "folder": str(folder), "files": files, "duration": round(duration, 2)}
        if warnings:
            manifest["warnings"] = warnings
        (folder / "publish.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        step(100, "готово")
        return manifest

    def _video_sources(self, data: dict[str, Any]) -> str:
        options = data.get("options") or {}
        song = data.get("song") or {}
        if options.get("mode") == "loop":
            model = options.get("video_model") or "AI видео модел"
            video = [f"- Една AI сцена ({model}), повторена в цикъл в MeloForge. Генерирано с AI; важат условията на "
                     "доставчика/модела."]
        else:
            video = ["- Визуализация на звука, направена локално в MeloForge (FFmpeg); без AI картини."]
        lines = ["ИЗТОЧНИЦИ И ЛИЦЕНЗИ", "", "Песен",
                 f"- „{data['title']}“, създадена в MeloForge (ACE-Step 1.5). Стил: {song.get('prompt') or song.get('genre') or '-'}",
                 "- Музиката и гласът са генерирани с AI; проверете условията на ACE-Step и на гласовия модел "
                 "(Seed-VC при клониран глас) преди търговска употреба.", "", "Видео", *video, "",
                 "Бележка: при качване отбележи съдържанието като синтетично (AI)."]
        return "\n".join(lines) + "\n"

    def _clip_social(self, data: dict[str, Any], video: Path, folder: Path, duration: float,
                     lyric_lines: list[tuple[float, float, str]], files: dict[str, str], warnings: list[str],
                     *, portrait: bool | None = None, step: Callable[[int, str], None] | None = None) -> None:
        """Shorts\\ (2-3 vertical parts under a minute) and TikTok\\ (the whole song 9:16), both with the song
        text on screen unless the clip already shows it, plus ready texts for each platform."""
        options = data.get("options") or {}
        if portrait is None:
            portrait = options.get("aspect") == "9:16"
        burned = bool(options.get("lyrics_on_screen")) or options.get("mode_used") == "lyrics"
        lyrics = None if burned else lyric_lines
        title = data["title"]
        base = safe_name(title)
        song = data.get("song") or {}
        tags = [t for t in tags_for(title, song.get("genre") or "", song.get("prompt") or "",
                                    extra=[title, song.get("genre") or ""], limit=8) if t]
        hashtags = " ".join("#" + re.sub(r"[\s\-'’]+", "", t) for t in tags if re.sub(r"[\s\-'’]+", "", t))
        artist = f" – {song['artist']}" if song.get("artist") else ""

        shorts_dir = folder / "Shorts"
        windows = short_windows((data.get("analysis") or {}).get("sections") or [], duration)
        made: list[tuple[str, dict[str, Any]]] = []
        if windows:
            shorts_dir.mkdir(exist_ok=True)
        for number, part in enumerate(windows, 1):
            if step:
                step(40 + int(40 * (number - 1) / len(windows)), f"Short {number}/{len(windows)}")
            dest = shorts_dir / f"{base} Short {number} - {safe_name(part['label'])}.mp4"
            try:
                self._vertical_cut(video, dest, start=part["start"], length=part["end"] - part["start"],
                                   portrait=portrait, lyrics=lyrics)
            except Exception as exc:  # one failing short must not cost the rest of the folder
                warnings.append(f"Short {number}: {getattr(exc, 'message', None) or exc}")
                continue
            files[f"short_{number}"] = f"Shorts/{dest.name}"
            made.append((dest.name, part))
        if made:
            lines = ["SHORTS (YouTube Shorts, Instagram/Facebook Reels)", ""]
            for number, (file_name, part) in enumerate(made, 1):
                lines += [f"{number}. {file_name}",
                          f"   Откъс: {stamp(part['start'])}–{stamp(part['end'])} ({part['label']}, "
                          f"{part['end'] - part['start']:.0f} s)",
                          f"   ЗАГЛАВИЕ: {(title + artist + ' – ' + part['label'])[:90]} #shorts",
                          f"   ОПИСАНИЕ: Цялата песен „{title}“ е в канала. {hashtags} #shorts", ""]
            lines += ["ВАЖНО ПРИ КАЧВАНЕ",
                      "- Отбележи съдържанието като синтетично (AI): музиката, гласът и картините са направени с AI.",
                      "- В YouTube свържи всеки Short с пълния клип („Свързано видео“)."]
            (shorts_dir / "shorts.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
            files["shorts_text"] = "Shorts/shorts.txt"
        elif windows:
            shutil.rmtree(shorts_dir, ignore_errors=True)

        tiktok_dir = folder / "TikTok"
        tiktok_dir.mkdir(exist_ok=True)
        if step:
            step(82, "TikTok")
        length = min(duration, TIKTOK_MAX)
        dest = tiktok_dir / f"{base} TikTok.mp4"
        try:
            self._vertical_cut(video, dest, start=0.0, length=length, portrait=portrait, lyrics=lyrics)
            files["tiktok"] = f"TikTok/{dest.name}"
        except Exception as exc:
            warnings.append(f"TikTok: {getattr(exc, 'message', None) or exc}")
        caption = f"{title}{artist} 🎵 {hashtags} #музика #fyp"
        lines = ["TIKTOK", "", "ВИДЕО", f"{dest.name} (9:16, {stamp(length)}"
                 + (", текстът на песента е на екрана" if lyrics or burned else "") + ")", "",
                 "НАДПИС (копирай)", caption[:2200], "",
                 "ВАЖНО ПРИ КАЧВАНЕ",
                 "- Включи „AI-generated content“ (Съдържание, генерирано с AI) в настройките на публикацията.",
                 "- Корица: избери кадър от припева."]
        if duration > TIKTOK_MAX:
            lines.append(f"- Песента е по-дълга от 10 минути: видеото спира на {stamp(TIKTOK_MAX)}.")
        (tiktok_dir / "tiktok.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        files["tiktok_text"] = "TikTok/tiktok.txt"

    def _clip_text(self, data: dict[str, Any], duration: float) -> str:
        song = data.get("song") or {}
        script = data.get("script") or {}
        names = {"intro": "Интро", "verse": "Куплет", "prechorus": "Преди припева", "chorus": "Припев",
                 "bridge": "Бридж", "outro": "Финал", "instrumental": "Инструментал"}
        sections = (data.get("analysis") or {}).get("sections") or []
        marks = chapters([(float(s["start"]), names.get(s["kind"], s["tag"])) for s in sections], duration)
        title = data["title"] + (f" – {song['artist']}" if song.get("artist") else "")
        lyrics = "\n".join(l["text"] for s in sections for l in s.get("lines") or [])
        tags = tags_for(data["title"], song.get("genre") or "", song.get("prompt") or "",
                        extra=[data["title"], "музикален клип", "music video", song.get("genre") or ""])
        lines = [f"ЗАГЛАВИЕ\n{title} (Официален клип)"[:110], "", "ОПИСАНИЕ",
                 (script.get("description") or "").strip() or f"Клип към песента „{data['title']}“.", ""]
        if marks:
            lines += ["Раздели:"] + [f"{stamp(t)} {n}" for t, n in marks] + [""]
        if lyrics:
            lines += ["Текст:", lyrics, ""]
        lines += ["ТАГОВЕ", ", ".join(t for t in tags if t), "",
                  "ВАЖНО ПРИ КАЧВАНЕ",
                  "- Отбележи „Променено или синтетично съдържание“: музиката, гласът и картините са направени с AI.",
                  "- Миниатюра: миниатюра.jpg (1280x720). Субтитри: файлът .srt (текстът на песента).",
                  f"- Дължина: {stamp(duration)}"]
        return "\n".join(lines).strip() + "\n"

    def _clip_sources(self, data: dict[str, Any]) -> str:
        song = data.get("song") or {}
        options = data.get("options") or {}
        shots = data.get("shots") or []
        lines = ["ИЗТОЧНИЦИ И ЛИЦЕНЗИ", "", "Песен",
                 f"- „{data['title']}“, създадена в MeloForge (ACE-Step 1.5). Стил: {song.get('prompt') or song.get('genre') or '-'}",
                 "- Музиката и гласът са генерирани с AI; проверете условията на ACE-Step и на гласовия модел "
                 "(Seed-VC при клониран глас) преди търговска употреба.", "",
                 "Сценарий", f"- {options.get('writer_model') or '-'} (езиков модел)", "", "Картини и видео (AI)"]
        ids = [s["asset_id"] for s in shots if s.get("asset_id")]
        for (kind, provider, model), count in sorted(self._models_used(ids).items()):
            lines.append(f"- {count} × {kind}: {model} ({provider}). Генерирано с AI; важат условията на доставчика/модела.")
        moving = [s for s in shots if s.get("motion") == "video" and s.get("video_path")]
        if moving:
            lines.append(f"- {len(moving)} видео кадъра: {options.get('video_model')} ({options.get('video_provider')})")
        lines += ["", "Бележка: при качване отбележи съдържанието като синтетично (AI)."]
        return "\n".join(lines) + "\n"

    # ------------------------------------------------------------ background jobs (publishing takes minutes on the CPU)
    def start_job(self, *, project: str | None = None, videos: dict[str, str] | None = None, song_dir: str = "",
                  source: str = "", lyrics_on_screen: bool = False, video_model: str = "",
                  social: bool = True) -> dict[str, Any]:
        """Start publishing a clip project or a finished video file in the background; poll ``job()``.
        Only the progress view lives in memory: the folder on disk is the result."""
        import threading
        import uuid

        if project:
            data = self.rt.musicvideo.load(project)
            if data.get("status") != "done":
                raise ValidationFailed(f"Клипът „{project}“ още не е готов.")
        else:
            if source not in VIDEO_SOURCES:
                raise ValidationFailed(f"Unknown video source: {source}")
            for key, path in (videos or {}).items():
                if key not in ("16x9", "9x16") or not Path(str(path)).is_file():
                    raise ValidationFailed(f"Видеото не е намерено: {path}")
            if not (videos or {}).get("16x9"):
                raise ValidationFailed("Липсва видеото 16:9.")
        job: dict[str, Any] = {"id": uuid.uuid4().hex[:12], "project": project, "status": "running", "pct": 0,
                               "stage": "започвам", "folder": None, "error": None, "manifest": None}
        self._jobs[job["id"]] = job

        def progress(pct: int, stage: str) -> None:
            job.update(pct=int(pct), stage=stage)

        def run() -> None:
            try:
                if project:
                    manifest = self.publish_clip(project, progress=progress)
                else:
                    manifest = self.publish_video(videos or {}, song_dir, source=source, lyrics_on_screen=lyrics_on_screen,
                                                  video_model=video_model, social=social, progress=progress)
                job.update(status="done", pct=100, stage="готово", folder=manifest["folder"], manifest=manifest)
            except Exception as exc:  # reported to the poller, never lost in a thread
                job.update(status="failed", stage="грешка", error=getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")

        threading.Thread(target=run, daemon=True, name=f"publish-{job['id']}").start()
        return dict(job)

    @property
    def _jobs(self) -> dict[str, dict[str, Any]]:
        if not hasattr(self, "_job_table"):
            self._job_table: dict[str, dict[str, Any]] = {}
        return self._job_table

    def job(self, job_id: str) -> dict[str, Any] | None:
        job = self._jobs.get(job_id)
        return dict(job) if job else None

    # ------------------------------------------------------------ opening
    def open_inside(self, folder: str) -> Path:
        """Open a folder in Explorer, but only one inside the publish root (callers pass paths over HTTP)."""
        root = self.root().resolve()
        target = Path(folder).expanduser().resolve()
        if target != root and root not in target.parents:
            raise ValidationFailed("Отварят се само папки от папката за публикуване.")
        self.open(target)
        return target

    def open(self, folder: Path) -> None:
        if not folder.exists():
            raise ValidationFailed(f"Папката още не съществува: {folder}")
        open_folder(folder)
