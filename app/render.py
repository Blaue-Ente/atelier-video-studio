from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.beats import flatten_beats
from app.errors import ValidationFailed
from app.ffmpeg_util import (
    GRADE_PRESETS,
    Ffmpeg,
    escape_drawtext,
    escape_subtitles_path,
    size_for,
)
from app.gallery import Gallery
from app.motion import xfade_name, zoompan_filter
from app.overlays import render_overlay_png
from app.paths import Paths
from app.projects import MontageProject
from app.sfx import ensure_sfx_library, resolve_sfx
from app.tts.base import WordTimestamp
from app.wavutil import write_silence_wav

XFADE = 0.4
CARD_SECS = 3.0
LUFS = -14.0
AUDIO_RATE = 48000


def split_duration(total: float, count: int) -> list[float]:
    """Split a scene's narration length across every attached asset."""
    total = max(0.2, float(total))
    n = max(1, int(count))
    if n == 1:
        return [round(total, 3)]
    head = [round(total / n, 3)] * (n - 1)
    tail = round(total - sum(head), 3)
    if tail < 0.05:
        tail = 0.05
    return head + [tail]


def xfade_hold(index: int, clip_count: int) -> float:
    """Extra frames so a 0.4s xfade overlaps instead of eating the next shot."""
    if clip_count <= 1 or index >= clip_count - 1:
        return 0.0
    return XFADE


@dataclass
class ShotPlan:
    scene_id: str
    source: str
    kind: str
    duration: float
    filters: list[str] = field(default_factory=list)
    transition: str | None = "xfade"
    loop: bool = False
    speed: float | None = None
    asset_id: str | None = None
    motion: str | None = None
    overlay: dict | None = None
    overlay_path: str | None = None
    beat_id: str | None = None
    sfx: list[dict] = field(default_factory=list)
    music_cue: str | None = None
    start: float = 0.0


@dataclass
class RenderPlan:
    width: int
    height: int
    fps: int
    preview: bool
    aspect: str
    shots: list[ShotPlan]
    grade: str
    grain: bool
    burn_subs: bool
    duck: bool
    lufs: float = LUFS
    watermark: str | None = None
    intro: str | None = None
    outro: str | None = None
    narration: str | None = None
    music: str | None = None
    subtitles: str | None = None
    commands: list[list[str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    beat_mode: bool = False
    sfx_cues: list[dict] = field(default_factory=list)
    music_stops: list[tuple[float, float]] = field(default_factory=list)
    music_gain: float = 0.35

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        return payload

    def joined_filters(self) -> str:
        parts: list[str] = []
        for shot in self.shots:
            parts.extend(shot.filters)
        for argv in self.commands:
            parts.extend(argv)
        return " ".join(parts)


class Renderer:
    def __init__(self, paths: Paths, ffmpeg: Ffmpeg, gallery: Gallery) -> None:
        self.paths = paths
        self.ffmpeg = ffmpeg
        self.gallery = gallery

    def build_plan(self, project: MontageProject, *, preview: bool = False, shorts: bool = False) -> RenderPlan:
        if flatten_beats(project.scenes):
            return self._build_beat_plan(project, preview=preview, shorts=shorts)
        return self._build_scene_plan(project, preview=preview, shorts=shorts)

    def _build_scene_plan(self, project: MontageProject, *, preview: bool = False, shorts: bool = False) -> RenderPlan:
        aspect = "9:16" if shorts else (project.aspect or "16:9")
        width, height = size_for(aspect, preview=preview)
        fps = 12 if preview else int(project.fps or 24)
        shots: list[ShotPlan] = []
        notes: list[str] = []
        for scene in project.scenes:
            duration = float(scene.duration or 4.0)
            sources = self._scene_sources(scene)
            if not sources:
                sources = [("", "image", None)]
            slices = split_duration(duration, len(sources))
            if len(sources) > 1:
                notes.append(f"{scene.id}: {len(sources)} assets split {duration:.2f}s")
            for index, ((source, kind, asset_id), slice_dur) in enumerate(zip(sources, slices), start=1):
                shot_id = scene.id if len(sources) == 1 else f"{scene.id}_{index:02d}"
                filters, loop, speed = self._shot_filters(
                    scene_id=shot_id,
                    kind=kind,
                    source=source,
                    duration=slice_dur,
                    width=width,
                    height=height,
                    fps=fps,
                    grade=project.grade or "none",
                    grain=bool(project.grain),
                    notes=notes,
                )
                shots.append(
                    ShotPlan(
                        scene_id=shot_id,
                        source=source or "",
                        kind=kind,
                        duration=slice_dur,
                        filters=filters,
                        transition="xfade",
                        loop=loop,
                        speed=speed,
                        asset_id=asset_id,
                    )
                )
        plan = RenderPlan(
            width=width,
            height=height,
            fps=fps,
            preview=preview,
            aspect=aspect,
            shots=shots,
            grade=project.grade or "none",
            grain=bool(project.grain),
            burn_subs=bool(project.burn_subs),
            duck=bool(project.music_asset_id),
            watermark=project.watermark,
            intro=project.intro_text,
            outro=project.outro_text,
            narration=project.narration_path,
            music=self._asset_path(project.music_asset_id) if project.music_asset_id else None,
            subtitles=project.srt_path if project.burn_subs else None,
            notes=notes,
            beat_mode=False,
            music_gain=0.35,
        )
        return plan

    def _build_beat_plan(self, project: MontageProject, *, preview: bool = False, shorts: bool = False) -> RenderPlan:
        aspect = "9:16" if shorts else (project.aspect or "16:9")
        width, height = size_for(aspect, preview=preview)
        fps = 12 if preview else int(project.fps or 24)
        ensure_sfx_library(self.paths)
        shots: list[ShotPlan] = []
        notes: list[str] = []
        sfx_cues: list[dict] = []
        music_stops: list[tuple[float, float]] = []
        stamps = _project_stamps(project)
        beats = flatten_beats(project.scenes)
        by_id = {beat.id: beat for beat in beats}
        for index, beat in enumerate(beats):
            end = beats[index + 1].start if index + 1 < len(beats) else beat.end
            duration = max(0.4, float(end) - float(beat.start))
            asset_id = beat.asset_id
            if not asset_id and beat.reuse_of:
                source = by_id.get(beat.reuse_of)
                asset_id = source.asset_id if source else None
            source, kind = self._beat_source(asset_id)
            filters, loop, speed = self._shot_filters(
                scene_id=beat.id,
                kind=kind,
                source=source,
                duration=duration,
                width=width,
                height=height,
                fps=fps,
                grade=project.grade or "none",
                grain=bool(project.grain),
                notes=notes,
                motion=beat.motion,
            )
            overlay_path = None
            if beat.overlay:
                overlay_dest = self.paths.render_dir / project.name / "overlays" / f"{beat.id}.png"
                overlay_path = str(
                    render_overlay_png(
                        beat.overlay,
                        overlay_dest,
                        width=width,
                        height=height,
                        paths=self.paths,
                    )
                    or ""
                ) or None
            shots.append(
                ShotPlan(
                    scene_id=beat.id,
                    source=source,
                    kind=kind,
                    duration=duration,
                    filters=filters,
                    transition=beat.transition_in or "cut",
                    loop=loop,
                    speed=speed,
                    asset_id=asset_id,
                    motion=beat.motion,
                    overlay=beat.overlay,
                    overlay_path=overlay_path,
                    beat_id=beat.id,
                    sfx=list(beat.sfx or []),
                    music_cue=beat.music_cue,
                    start=float(beat.start),
                )
            )
            if beat.music_cue == "stop":
                music_stops.append((float(beat.start), float(end)))
            for cue in beat.sfx or []:
                wav = resolve_sfx(self.paths, str(cue.get("id") or ""))
                if not wav:
                    continue
                at = _sfx_time(cue, beat, stamps)
                sfx_cues.append(
                    {
                        "id": cue.get("id"),
                        "path": str(wav),
                        "at": at,
                        "gain_db": float(cue.get("gain_db") or -6),
                    }
                )
        notes.append(f"beat-mode {len(shots)} shots, hard cuts unless flagged")
        return RenderPlan(
            width=width,
            height=height,
            fps=fps,
            preview=preview,
            aspect=aspect,
            shots=shots,
            grade=project.grade or "none",
            grain=bool(project.grain),
            burn_subs=bool(project.burn_subs),
            duck=bool(project.music_asset_id) or True,
            watermark=project.watermark,
            intro=None,
            outro=None,
            narration=project.narration_path,
            music=self._asset_path(project.music_asset_id) if project.music_asset_id else _default_bed(self.paths),
            subtitles=project.srt_path if project.burn_subs else None,
            notes=notes,
            beat_mode=True,
            sfx_cues=sfx_cues,
            music_stops=music_stops,
            music_gain=0.10,
        )

    def _beat_source(self, asset_id: str | None) -> tuple[str, str]:
        if not asset_id:
            return "", "image"
        try:
            asset = self.gallery.get(asset_id)
        except Exception:
            return "", "image"
        kind = "image" if asset.kind == "image" else "video"
        return asset.path, kind

    def render(
        self,
        project: MontageProject,
        *,
        preview: bool = False,
        shorts: bool = False,
        dest: Path | None = None,
        progress=None,
    ) -> tuple[Path, RenderPlan]:
        self.ffmpeg.require()
        if not project.scenes:
            raise ValidationFailed("Project has no scenes. Split a script or narrate first.")
        plan = self.build_plan(project, preview=preview, shorts=shorts)
        work = self.paths.render_dir / project.name / ("preview" if preview else "final")
        if shorts:
            work = work.parent / (work.name + "-shorts")
        work.mkdir(parents=True, exist_ok=True)
        clip_paths: list[Path] = []
        n_clips = len(plan.shots) + (1 if plan.intro else 0) + (1 if plan.outro else 0)
        clip_index = 0
        if plan.intro:
            if progress:
                progress(5, "Intro card")
            intro = work / "intro.mp4"
            self._title_card(plan, plan.intro, intro, CARD_SECS + xfade_hold(clip_index, n_clips))
            clip_paths.append(intro)
            plan.commands.append(["ffmpeg", "title-card", "intro"])
            clip_index += 1
        total = max(1, len(plan.shots))
        for index, shot in enumerate(plan.shots):
            if progress:
                progress(10 + int(index / total * 50), f"Shot {shot.scene_id}")
            clip = work / f"{shot.scene_id}.mp4"
            hold = 0.0 if plan.beat_mode else xfade_hold(clip_index, n_clips)
            self._render_shot(plan, shot, clip, hold=hold)
            clip_paths.append(clip)
            clip_index += 1
        if plan.outro:
            if progress:
                progress(62, "Outro card")
            outro = work / "outro.mp4"
            self._title_card(plan, plan.outro, outro, CARD_SECS + xfade_hold(clip_index, n_clips))
            clip_paths.append(outro)
            plan.commands.append(["ffmpeg", "title-card", "outro"])
        if progress:
            progress(70, "Crossfades")
        visual = work / "visual.mp4"
        if plan.beat_mode:
            self._concat_beats(plan, clip_paths, visual)
        else:
            self._concat_xfade(plan, clip_paths, visual)
        if progress:
            progress(76, "Pad to narration")
        visual = self._pad_visual_to_narration(plan, visual, work / "visual-padded.mp4")
        if progress:
            progress(82, "Mix audio")
        mixed = work / "mixed.mp4"
        if plan.beat_mode:
            self._mix_audio_beats(plan, visual, mixed)
        else:
            self._mix_audio(plan, visual, mixed)
        if progress:
            progress(90, "Grade / subs / watermark")
        dest = dest or work / ("preview.mp4" if preview else ("shorts.mp4" if shorts else "final.mp4"))
        self._finish(plan, mixed, dest)
        # Per-shot clips and intermediate mixes can be gigabytes; only the finished video is kept.
        made = [*clip_paths, work / "visual.mp4", work / "visual-padded.mp4", mixed,
                work / "visual.concat.txt", work / "visual.silence.wav"]
        for path in made:
            if path != dest:
                path.unlink(missing_ok=True)
        if progress:
            progress(100, "Render complete")
        return dest, plan

    def _scene_sources(self, scene: SceneState) -> list[tuple[str, str, str | None]]:
        found: list[tuple[str, str, str | None]] = []
        for asset_id in scene.asset_ids:
            try:
                asset = self.gallery.get(asset_id)
            except Exception:
                continue
            kind = "image" if asset.kind == "image" else "video"
            found.append((asset.path, kind, asset.id))
        return found

    def _asset_path(self, asset_id: str | None) -> str | None:
        if not asset_id:
            return None
        try:
            return self.gallery.get(asset_id).path
        except Exception:
            return None

    def _shot_filters(
        self,
        *,
        scene_id: str,
        kind: str,
        source: str,
        duration: float,
        width: int,
        height: int,
        fps: int,
        grade: str,
        grain: bool,
        notes: list[str],
        motion: str | None = None,
    ) -> tuple[list[str], bool, float | None]:
        filters = [
            f"scale={width}:{height}:force_original_aspect_ratio=increase",
            f"crop={width}:{height}",
        ]
        loop = False
        speed = None
        if kind == "image":
            filters.append("zoompan")
            if motion:
                filters.append(f"motion={motion}")
            filters.append(f"fps={fps}")
            notes.append(f"{scene_id}: Ken Burns still" + (f" ({motion})" if motion else ""))
        else:
            src_dur = self.ffmpeg.probe_duration(Path(source)) if source and Path(source).is_file() else 0.0
            if src_dur > 0.05:
                ratio = src_dur / duration
                if 0.5 <= ratio <= 2.0 and abs(1.0 - ratio) > 0.04:
                    speed = round(ratio, 3)
                    filters.append(f"setpts=PTS/{speed}")
                    notes.append(f"{scene_id}: speed-ramp {speed}")
                elif src_dur < duration:
                    loop = True
                    filters.append("loop")
                    notes.append(f"{scene_id}: loop clip to narration")
                else:
                    filters.append(f"trim=duration={duration:.3f}")
                    notes.append(f"{scene_id}: trim clip to narration")
            else:
                loop = True
                filters.append("loop")
        grade_filter = GRADE_PRESETS.get(grade or "none") or ""
        if grade_filter:
            filters.append(grade_filter)
        if grain:
            filters.append("noise=alls=10:allf=t")
        return filters, loop, speed

    def _render_shot(self, plan: RenderPlan, shot: ShotPlan, dest: Path, *, hold: float = 0.0) -> None:
        duration = shot.duration + hold
        vf = self._shot_filter(plan, shot, duration=duration)
        overlay = Path(shot.overlay_path) if shot.overlay_path else None
        args: list[str] = []
        if shot.source and Path(shot.source).is_file() and shot.kind == "image":
            args += ["-loop", "1", "-i", shot.source]
        elif shot.source and Path(shot.source).is_file():
            if shot.loop:
                args += ["-stream_loop", "-1"]
            args += ["-i", shot.source]
        else:
            color = f"color=c=0x12151c:s={plan.width}x{plan.height}:d={duration:.3f}:r={plan.fps}"
            args += ["-f", "lavfi", "-i", color]
            if not overlay:
                label = escape_drawtext(shot.scene_id)
                vf = f"drawtext=text='{label}':x=(w-text_w)/2:y=(h-text_h)/2:fontsize=48:fontcolor=white"
        if overlay and overlay.is_file():
            args += ["-i", str(overlay)]
            filter_complex = (
                f"[0:v]{vf}[base];[1:v]format=rgba,scale={plan.width}:{plan.height}[ov];"
                f"[base][ov]overlay=0:0[out]"
            )
            args += ["-t", f"{duration:.3f}", "-filter_complex", filter_complex, "-map", "[out]", "-an"]
        else:
            args += ["-t", f"{duration:.3f}", "-vf", vf, "-an"]
        args += self._encode_args(plan) + [str(dest)]
        self.ffmpeg.ffmpeg(args)
        plan.commands.append(["ffmpeg", *args])

    def _shot_filter(self, plan: RenderPlan, shot: ShotPlan, *, duration: float | None = None) -> str:
        play = duration if duration is not None else shot.duration
        parts = [
            f"scale={plan.width}:{plan.height}:force_original_aspect_ratio=increase",
            f"crop={plan.width}:{plan.height}",
        ]
        if shot.kind == "image":
            frames = max(1, int(play * plan.fps))
            parts.append(
                zoompan_filter(
                    shot.motion,
                    frames=frames,
                    width=plan.width,
                    height=plan.height,
                    fps=plan.fps,
                )
            )
        elif shot.speed:
            parts.append(f"setpts=PTS/{shot.speed}")
        grade = GRADE_PRESETS.get(plan.grade) or ""
        if grade:
            parts.append(grade)
        if plan.grain:
            parts.append("noise=alls=10:allf=t")
        parts.append("format=yuv420p")
        return ",".join(parts)

    def _title_card(self, plan: RenderPlan, text: str, dest: Path, duration: float) -> None:
        label = escape_drawtext(text[:80])
        vf = f"drawtext=text='{label}':x=(w-text_w)/2:y=(h-text_h)/2:fontsize=56:fontcolor=white"
        args = [
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x0b0e14:s={plan.width}x{plan.height}:d={duration:.3f}:r={plan.fps}",
            "-vf",
            vf,
            "-an",
            *self._encode_args(plan),
            str(dest),
        ]
        self.ffmpeg.ffmpeg(args)

    def _concat_xfade(self, plan: RenderPlan, clips: list[Path], dest: Path) -> None:
        if not clips:
            raise ValidationFailed("No shots to concatenate.")
        if len(clips) == 1:
            dest.write_bytes(clips[0].read_bytes())
            plan.commands.append(["copy", str(clips[0]), str(dest)])
            return
        n = len(clips)
        inputs: list[str] = []
        for clip in clips:
            inputs += ["-i", str(clip)]
        filters = []
        last = "0:v"
        cursor = 0.0
        durations = []
        for clip in clips:
            durations.append(self.ffmpeg.probe_duration(clip) or 3.0)
        for index in range(1, n):
            offset = max(0.05, cursor + durations[index - 1] - XFADE)
            out = f"xf{index}"
            filters.append(
                f"[{last}][{index}:v]xfade=transition=fade:duration={XFADE}:offset={offset:.3f}[{out}]"
            )
            last = out
            cursor = offset
        filter_complex = ";".join(filters)
        args = [*inputs, "-filter_complex", filter_complex, "-map", f"[{last}]", "-an", *self._encode_args(plan), str(dest)]
        self.ffmpeg.ffmpeg(args)
        plan.commands.append(["ffmpeg", *args])

    def _concat_beats(self, plan: RenderPlan, clips: list[Path], dest: Path) -> None:
        if not clips:
            raise ValidationFailed("No shots to concatenate.")
        if len(clips) == 1:
            dest.write_bytes(clips[0].read_bytes())
            plan.commands.append(["copy", str(clips[0]), str(dest)])
            return
        needs_xfade = any(xfade_name(shot.transition) for shot in plan.shots[1:])
        if not needs_xfade:
            self._concat_demux(plan, clips, dest)
            return
        n = len(clips)
        inputs: list[str] = []
        for clip in clips:
            inputs += ["-i", str(clip)]
        filters = []
        last = "0:v"
        cursor = 0.0
        durations = [self.ffmpeg.probe_duration(clip) or 3.0 for clip in clips]
        for index in range(1, n):
            trans = xfade_name(plan.shots[index].transition if index < len(plan.shots) else "cut")
            prev = durations[index - 1]
            if trans:
                offset = max(0.05, cursor + prev - 0.25)
                out = f"xf{index}"
                filters.append(f"[{last}][{index}:v]xfade=transition={trans}:duration=0.25:offset={offset:.3f}[{out}]")
                last = out
                cursor = offset
            else:
                out = f"c{index}"
                filters.append(f"[{last}][{index}:v]concat=n=2:v=1:a=0[{out}]")
                last = out
                cursor += prev
        filter_complex = ";".join(filters)
        args = [*inputs, "-filter_complex", filter_complex, "-map", f"[{last}]", "-an", *self._encode_args(plan), str(dest)]
        self.ffmpeg.ffmpeg(args)
        plan.commands.append(["ffmpeg", *args])

    def _concat_demux(self, plan: RenderPlan, clips: list[Path], dest: Path) -> None:
        lst = dest.with_suffix(".concat.txt")
        lst.write_text("".join(f"file '{clip.as_posix()}'\n" for clip in clips), encoding="utf-8")
        args = ["-f", "concat", "-safe", "0", "-i", str(lst), "-an", *self._encode_args(plan), str(dest)]
        self.ffmpeg.ffmpeg(args)
        plan.commands.append(["ffmpeg", *args])

    def _media_duration(self, path: Path | None) -> float:
        if not path or not Path(path).is_file():
            return 0.0
        return float(self.ffmpeg.probe_duration(Path(path)) or 0.0)

    def _pad_visual_to_narration(self, plan: RenderPlan, visual: Path, dest: Path) -> Path:
        audio_dur = self._media_duration(Path(plan.narration) if plan.narration else None)
        video_dur = self._media_duration(visual)
        if audio_dur <= 0.05:
            return visual
        pad = audio_dur - video_dur
        if pad <= 0.02:
            return visual
        args = [
            "-i",
            str(visual),
            "-vf",
            f"tpad=stop_mode=clone:stop_duration={pad:.3f}",
            "-an",
            *self._encode_args(plan),
            str(dest),
        ]
        self.ffmpeg.ffmpeg(args)
        plan.commands.append(["ffmpeg", *args])
        plan.notes.append(f"held last frame {pad:.2f}s so picture covers narration")
        return dest

    def _mix_audio(self, plan: RenderPlan, visual: Path, dest: Path) -> None:
        narration = Path(plan.narration) if plan.narration else None
        if not narration or not narration.is_file():
            silent = visual.with_suffix(".silence.wav")
            total = sum(shot.duration for shot in plan.shots) + (CARD_SECS if plan.intro else 0) + (
                CARD_SECS if plan.outro else 0
            )
            write_silence_wav(silent, max(1.0, total))
            narration = silent
        music = Path(plan.music) if plan.music else None
        args = ["-i", str(visual), "-i", str(narration)]
        filters = ["[1:a]aformat=sample_fmts=fltp:channel_layouts=stereo[narr]"]
        map_audio = "[narr]"
        if music and music.is_file():
            # The voice both drives the ducking and is mixed in; a labelled output feeds one filter only.
            filters[0] = "[1:a]aformat=sample_fmts=fltp:channel_layouts=stereo,asplit=2[narr][narrkey]"
            args += ["-i", str(music)]
            filters.append("[2:a]aformat=sample_fmts=fltp:channel_layouts=stereo,volume=0.35[mus]")
            filters.append(
                "[mus][narrkey]sidechaincompress=threshold=0.05:ratio=8:attack=40:release=280:makeup=2[ducked]"
            )
            filters.append("[ducked][narr]amix=inputs=2:duration=longest:dropout_transition=2[mix]")
            map_audio = "[mix]"
            plan.duck = True
        # loudnorm often emits 96/192 kHz; resample to 48 kHz immediately after.
        filters.append(
            f"{map_audio}loudnorm=I={LUFS}:TP=-1.5:LRA=11,aresample={AUDIO_RATE}[aout]"
        )
        filter_complex = ";".join(filters)
        args += [
            "-filter_complex",
            filter_complex,
            "-map",
            "0:v",
            "-map",
            "[aout]",
            *self._audio_encode_args(),
            *self._encode_args(plan),
            str(dest),
        ]
        self.ffmpeg.ffmpeg(args)
        plan.commands.append(["ffmpeg", *args])

    def _mix_audio_beats(self, plan: RenderPlan, visual: Path, dest: Path) -> None:
        narration = Path(plan.narration) if plan.narration else None
        if not narration or not narration.is_file():
            silent = visual.with_suffix(".silence.wav")
            total = sum(shot.duration for shot in plan.shots)
            write_silence_wav(silent, max(1.0, total))
            narration = silent
        args = ["-i", str(visual), "-i", str(narration)]
        filters = ["[1:a]aformat=sample_fmts=fltp:channel_layouts=stereo[narr]"]
        next_index = 2
        music = Path(plan.music) if plan.music else None
        map_voice = "[narr]"
        if music and music.is_file():
            # The voice both drives the ducking and is mixed in; a labelled output feeds one filter only.
            filters[0] = "[1:a]aformat=sample_fmts=fltp:channel_layouts=stereo,asplit=2[narr][narrkey]"
            args += ["-i", str(music)]
            mus_label = f"{next_index}:a"
            next_index += 1
            vol = plan.music_gain if plan.music_gain else 0.10
            mus_chain = f"[{mus_label}]aformat=sample_fmts=fltp:channel_layouts=stereo,volume={vol}"
            if plan.music_stops:
                enable = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in plan.music_stops)
                mus_chain += f",volume=0:enable='{enable}'"
            mus_chain += "[mus]"
            filters.append(mus_chain)
            filters.append(
                "[mus][narrkey]sidechaincompress=threshold=0.05:ratio=8:attack=40:release=280:makeup=2[ducked]"
            )
            filters.append("[ducked][narr]amix=inputs=2:duration=longest:dropout_transition=2[mix]")
            map_voice = "[mix]"
            plan.duck = True
        sfx_labels = []
        for cue in plan.sfx_cues:
            path = Path(cue["path"])
            if not path.is_file():
                continue
            args += ["-i", str(path)]
            delay = max(0, int(float(cue.get("at") or 0) * 1000))
            gain = 10 ** (float(cue.get("gain_db") or -6) / 20.0)
            label = f"sfx{len(sfx_labels)}"
            filters.append(
                f"[{next_index}:a]aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"adelay={delay}|{delay},volume={gain:.3f}[{label}]"
            )
            sfx_labels.append(f"[{label}]")
            next_index += 1
        mix_in = map_voice
        if sfx_labels:
            n = 1 + len(sfx_labels)
            joined = "".join([mix_in, *sfx_labels])
            filters.append(f"{joined}amix=inputs={n}:duration=longest:dropout_transition=2[mixsfx]")
            mix_in = "[mixsfx]"
        filters.append(f"{mix_in}loudnorm=I={LUFS}:TP=-1.5:LRA=11,aresample={AUDIO_RATE}[aout]")
        args += [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "0:v",
            "-map",
            "[aout]",
            *self._audio_encode_args(),
            *self._encode_args(plan),
            str(dest),
        ]
        self.ffmpeg.ffmpeg(args)
        plan.commands.append(["ffmpeg", *args])

    def _finish(self, plan: RenderPlan, src: Path, dest: Path) -> None:
        vf_parts: list[str] = []
        if plan.subtitles and Path(plan.subtitles).is_file():
            vf_parts.append(f"subtitles='{escape_subtitles_path(Path(plan.subtitles))}'")
        if plan.watermark:
            label = escape_drawtext(plan.watermark)
            vf_parts.append(
                f"drawtext=text='{label}':x=w-tw-24:y=h-th-18:fontsize=22:fontcolor=white@0.55"
            )
        args = ["-i", str(src)]
        if vf_parts:
            args += ["-vf", ",".join(vf_parts)]
        args += [*self._audio_encode_args(), *self._encode_args(plan), str(dest)]
        self.ffmpeg.ffmpeg(args)
        plan.commands.append(["ffmpeg", *args])

    def _encode_args(self, plan: RenderPlan) -> list[str]:
        if plan.preview:
            return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "32", "-pix_fmt", "yuv420p", "-r", str(plan.fps)]
        return ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(plan.fps)]

    def _audio_encode_args(self) -> list[str]:
        return ["-c:a", "aac", "-b:a", "192k", "-ar", str(AUDIO_RATE)]


def _project_stamps(project: MontageProject) -> list[WordTimestamp]:
    out: list[WordTimestamp] = []
    offset = 0.0
    for scene in project.scenes:
        local: list[WordTimestamp] = []
        for item in scene.timestamps or []:
            if isinstance(item, dict) and item.get("word"):
                local.append(
                    WordTimestamp(
                        word=str(item["word"]),
                        start=float(item.get("start") or 0) + offset,
                        end=float(item.get("end") or 0) + offset,
                    )
                )
        out.extend(local)
        offset += float(scene.duration or 0)
    return out


def _sfx_time(cue: dict, beat, stamps: list[WordTimestamp]) -> float:
    word = str(cue.get("at_word") or "").lower()
    if word:
        for stamp in stamps:
            if word in stamp.word.lower() and beat.start - 0.05 <= stamp.start <= beat.end + 0.05:
                return stamp.start
        for stamp in stamps:
            if word in stamp.word.lower():
                return stamp.start
    return float(beat.start)


def _default_bed(paths: Paths) -> str | None:
    ensure_sfx_library(paths)
    wav = resolve_sfx(paths, "bed_tension_low")
    return str(wav) if wav else None


def legacy_plan_fingerprint(plan: RenderPlan) -> dict:
    """Stable subset used to prove old (no-beat) projects still plan the v1.2.2 path."""
    return {
        "width": plan.width,
        "height": plan.height,
        "grade": plan.grade,
        "grain": plan.grain,
        "intro": plan.intro,
        "outro": plan.outro,
        "beat_mode": plan.beat_mode,
        "music_gain": plan.music_gain,
        "shots": [
            {
                "scene_id": shot.scene_id,
                "kind": shot.kind,
                "duration": round(shot.duration, 3),
                "transition": shot.transition,
                "filters": list(shot.filters),
                "motion": shot.motion,
            }
            for shot in plan.shots
        ],
    }
