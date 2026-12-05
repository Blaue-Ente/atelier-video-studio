from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.errors import ValidationFailed

GRADE_PRESETS: dict[str, str] = {
    "none": "",
    "steel_blue_night": "eq=contrast=1.08:brightness=-0.05:saturation=0.82,colorbalance=rs=-0.10:gs=-0.02:bs=0.14:rm=-0.06:bm=0.10",
    "warm_gold": "eq=contrast=1.05:brightness=0.02:saturation=1.05,colorbalance=rs=0.10:gs=0.02:bs=-0.08",
    "bleach": "eq=contrast=1.2:brightness=0.04:saturation=0.55",
    "teal_orange": "eq=contrast=1.1:saturation=1.15,colorbalance=rs=0.12:bs=-0.08:rm=0.06:bm=-0.04",
}

ASPECT_SIZES = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
}

INSTALL_HINT = {
    "linux": "sudo apt install ffmpeg   # or: sudo dnf install ffmpeg",
    "windows": "winget install Gyan.FFmpeg   # or: choco install ffmpeg",
    "macos": "brew install ffmpeg",
}

Runner = Callable[..., subprocess.CompletedProcess]


@dataclass
class FfmpegCall:
    argv: list[str]
    stdout: str = ""
    stderr: str = ""
    returncode: int = 0


class Ffmpeg:
    def __init__(self, runner: Runner | None = None, *, binary: str | None = None) -> None:
        self.runner = runner
        self.binary = binary or shutil.which("ffmpeg") or "ffmpeg"
        self.probe_binary = shutil.which("ffprobe") or "ffprobe"
        self.calls: list[FfmpegCall] = []

    def available(self) -> bool:
        if self.runner is not None:
            return True
        return shutil.which("ffmpeg") is not None

    def require(self) -> None:
        if not self.available():
            raise ValidationFailed(
                "ffmpeg is required to assemble a montage. "
                f"Linux: {INSTALL_HINT['linux']}  Windows: {INSTALL_HINT['windows']}",
                supported={"install_hint": INSTALL_HINT},
            )

    def public_info(self) -> dict[str, Any]:
        return {
            "available": self.available(),
            "binary": self.binary if self.available() else None,
            "install_hint": INSTALL_HINT,
        }

    def run(self, argv: list[str], *, timeout: float = 3600) -> subprocess.CompletedProcess:
        self.calls.append(FfmpegCall(argv=list(argv)))
        if self.runner is not None:
            result = self.runner(argv)
            if isinstance(result, subprocess.CompletedProcess):
                return result
            return subprocess.CompletedProcess(argv, 0, stdout=str(result or ""), stderr="")
        completed = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        if completed.returncode != 0:
            raise ValidationFailed(f"ffmpeg failed: {_error_tail(completed.stderr or completed.stdout or '')}")
        return completed

    def probe_duration(self, path: Path) -> float:
        if path.suffix.lower() == ".wav":
            try:
                from app.wavutil import wav_duration

                return wav_duration(path)
            except Exception:
                pass
        argv = [
            self.probe_binary if self.runner is None else "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
        result = self.run(argv, timeout=30)
        try:
            payload = json.loads(result.stdout or "{}")
            # A clip lasts as long as its picture: some generators (Modal LTX) write an audio track twice as
            # long, which makes the file report the longer length. Cover art in audio files is not a picture.
            for stream in payload.get("streams") or []:
                if stream.get("codec_type") != "video" or (stream.get("disposition") or {}).get("attached_pic"):
                    continue
                try:
                    if stream.get("duration"):
                        return float(stream["duration"])
                except (TypeError, ValueError):
                    continue  # "N/A" or similar: this stream says nothing, so the next one (or the file) decides
            return float(payload.get("format", {}).get("duration") or 0)
        except (json.JSONDecodeError, TypeError, ValueError):
            return 0.0

    def ffmpeg(self, args: list[str], *, timeout: float = 3600) -> subprocess.CompletedProcess:
        binary = self.binary if self.runner is None else "ffmpeg"
        return self.run([binary, "-y", *args], timeout=timeout)


_BANNER = ("ffmpeg version", "ffprobe version", "built with", "configuration:", "lib")


def _error_tail(text: str, limit: int = 900) -> str:
    """The cause of an ffmpeg failure is at the end; the start is the build banner."""
    lines = [line.rstrip() for line in (text or "").splitlines() if line.strip()]
    useful = [line for line in lines if not line.strip().startswith(_BANNER)]
    tail = "\n".join(useful or lines)
    return (tail[-limit:] if len(tail) > limit else tail) or "ffmpeg failed"


def escape_drawtext(text: str) -> str:
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
    )


def escape_subtitles_path(path: Path) -> str:
    return str(path.resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def size_for(aspect: str, *, preview: bool = False) -> tuple[int, int]:
    width, height = ASPECT_SIZES.get(aspect, ASPECT_SIZES["16:9"])
    if preview:
        if width >= height:
            return 640, 360
        return 360, 640
    return width, height
