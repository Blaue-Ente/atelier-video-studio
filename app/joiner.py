"""Join the person's own clips and photos into one video.

Every piece is first re-encoded to the same frame size, frame rate and audio format (clips keep
their whole frame, padded with black; photos get a slow Ken Burns move and silence), so the
pieces can then be joined with plain cuts or with crossfades. Optional music is mixed under.
The result goes into the gallery like any rendered video.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from app.errors import AtelierError, ValidationFailed
from app.gallery import Gallery
from app.motion import zoompan_filter
from app.paths import Paths

SIZES = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080)}
FPS = 30
AUDIO_RATE = 48000
ENCODE = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS),
          "-c:a", "aac", "-b:a", "192k", "-ar", str(AUDIO_RATE), "-ac", "2"]
SILENCE = ["-f", "lavfi", "-i", f"anullsrc=r={AUDIO_RATE}:cl=stereo"]


class ClipJoiner:
    def __init__(self, paths: Paths, gallery: Gallery, ffmpeg: Any) -> None:
        self.paths = paths
        self.gallery = gallery
        self.ffmpeg = ffmpeg

    # --- probing ---

    def _probe(self, path: Path) -> tuple[float, bool]:
        duration = float(self.ffmpeg.probe_duration(path) or 0.0)
        probe = self.ffmpeg.probe_binary if self.ffmpeg.runner is None else "ffprobe"
        result = self.ffmpeg.run([probe, "-v", "quiet", "-print_format", "json", "-show_streams", str(path)],
                                 timeout=60)
        try:
            streams = json.loads(result.stdout or "{}").get("streams") or []
        except ValueError:
            streams = []
        return duration, any(s.get("codec_type") == "audio" for s in streams)

    # --- pieces ---

    def _segment(self, item: dict[str, Any], dest: Path, *, size: tuple[int, int], keep_audio: bool,
                 image_seconds: float) -> None:
        asset = self.gallery.get(str(item.get("asset_id") or ""))
        src = Path(asset.path)
        width, height = size
        seconds = item.get("seconds")
        if asset.kind == "image":
            play = float(seconds or image_seconds)
            frames = max(1, int(play * FPS))
            vf = (f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
                  f"{zoompan_filter(item.get('motion') or 'push_in', frames=frames, width=width, height=height, fps=FPS)},"
                  "setsar=1,format=yuv420p")
            args = ["-loop", "1", "-t", f"{play:g}", "-i", str(src), *SILENCE,
                    "-map", "0:v", "-map", "1:a", "-vf", vf, "-t", f"{play:g}"]
        elif asset.kind == "video":
            _duration, has_audio = self._probe(src)
            vf = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                  f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps={FPS},format=yuv420p")
            args = ["-i", str(src)]
            if keep_audio and has_audio:
                args += ["-map", "0:v:0", "-map", "0:a:0"]
            else:
                args += [*SILENCE, "-map", "0:v:0", "-map", "1:a", "-shortest"]
            args += ["-vf", vf]
            if seconds:
                args += ["-t", f"{float(seconds):g}"]
        else:
            raise ValidationFailed(f"„{asset.title or asset.id}“ е {asset.kind}, а не клип или снимка.")
        self.ffmpeg.ffmpeg([*args, *ENCODE, str(dest)])

    # --- joining ---

    def _concat(self, pieces: list[Path], dest: Path, fade: float) -> None:
        if len(pieces) == 1:
            dest.write_bytes(pieces[0].read_bytes())
            return
        if fade <= 0:
            listing = dest.with_suffix(".txt")
            listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in pieces), encoding="utf-8")
            self.ffmpeg.ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(dest)])
            return
        inputs: list[str] = []
        for piece in pieces:
            inputs += ["-i", str(piece)]
        durations = [float(self.ffmpeg.probe_duration(p) or 0.0) for p in pieces]
        filters = []
        video, audio, cursor = "0:v", "0:a", 0.0
        for index in range(1, len(pieces)):
            # A crossfade can be at most as long as the shorter of the two pieces.
            step = min(fade, durations[index - 1] / 2 or fade, durations[index] / 2 or fade)
            cursor = max(0.0, cursor + durations[index - 1] - step)
            filters.append(f"[{video}][{index}:v]xfade=transition=fade:duration={step:g}:offset={cursor:.3f}[v{index}]")
            filters.append(f"[{audio}][{index}:a]acrossfade=d={step:g}[a{index}]")
            video, audio = f"v{index}", f"a{index}"
        self.ffmpeg.ffmpeg([*inputs, "-filter_complex", ";".join(filters), "-map", f"[{video}]", "-map", f"[{audio}]",
                            *ENCODE, str(dest)])

    def _add_music(self, video: Path, music: Path, dest: Path, volume: float) -> None:
        mix = (f"[1:a]volume={volume:g}[m];[0:a][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]")
        self.ffmpeg.ffmpeg(["-i", str(video), "-stream_loop", "-1", "-i", str(music), "-filter_complex", mix,
                            "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                            "-shortest", str(dest)])

    def join(
        self,
        items: list[dict[str, Any]],
        *,
        aspect: str = "16:9",
        keep_audio: bool = True,
        fade: float = 0.0,
        image_seconds: float = 4.0,
        music_asset_id: str | None = None,
        music_volume: float = 0.25,
        title: str = "",
    ):
        if not items:
            raise ValidationFailed("Избери поне един клип или снимка.")
        if aspect not in SIZES:
            raise ValidationFailed(f"Форматът трябва да е един от {', '.join(SIZES)}.")
        for item in items:
            if not isinstance(item, dict) or not item.get("asset_id"):
                raise ValidationFailed("Всеки елемент трябва да има asset_id.")
            self.gallery.get(str(item["asset_id"]))  # 404 before any work starts
        music = None
        if music_asset_id:
            music = self.gallery.get(music_asset_id)
            if music.kind not in {"audio", "video"}:
                raise ValidationFailed("Музиката трябва да е аудио файл.")
        self.ffmpeg.require()
        with tempfile.TemporaryDirectory(prefix="atelier-join-") as tmp:
            work = Path(tmp)
            pieces = []
            for index, item in enumerate(items):
                piece = work / f"{index:03d}.seg.mp4"
                self._segment(item, piece, size=SIZES[aspect], keep_audio=keep_audio, image_seconds=image_seconds)
                pieces.append(piece)
            joined = work / "joined.mp4"
            self._concat(pieces, joined, max(0.0, float(fade or 0)))
            final = joined
            if music is not None:
                final = work / "with-music.mp4"
                self._add_music(joined, Path(music.path), final, max(0.0, min(1.0, float(music_volume))))
            if not final.is_file():
                raise AtelierError("ffmpeg не създаде видеото.", code="render", status_code=500)
            return self.gallery.ingest_path(
                final,
                kind="video",
                title=title or f"Съединени {len(items)} клипа",
                tags=["join"],
                source="join",
                extra={"items": items, "aspect": aspect, "fade": fade, "keep_audio": keep_audio},
            )
