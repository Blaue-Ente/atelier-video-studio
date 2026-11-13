from __future__ import annotations

import math
import struct
import wave
from pathlib import Path


def write_float_wav(path: Path, samples, rate: int = 24000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    values = list(samples)
    frames = bytearray()
    for sample in values:
        clipped = max(-1.0, min(1.0, float(sample)))
        frames.extend(struct.pack("<h", int(clipped * 32767)))
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(rate) or 24000)
        handle.writeframes(bytes(frames))
    return path


def write_silence_wav(path: Path, duration: float, rate: int = 24000) -> Path:
    duration = max(0.05, float(duration))
    n = int(rate * duration)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * n)
    return path


def write_tone_wav(path: Path, duration: float, rate: int = 24000, hz: float = 220.0) -> Path:
    duration = max(0.05, float(duration))
    n = int(rate * duration)
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = bytearray()
    for i in range(n):
        sample = int(8000 * math.sin(2 * math.pi * hz * i / rate))
        frames.extend(struct.pack("<h", sample))
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(frames))
    return path


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "r") as handle:
        frames = handle.getnframes()
        rate = handle.getframerate() or 1
        return frames / float(rate)


def concat_wavs(paths: list[Path], dest: Path) -> Path:
    if not paths:
        raise ValueError("No WAV files to concatenate.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    params = None
    frames = bytearray()
    for path in paths:
        with wave.open(str(path), "r") as handle:
            current = handle.getparams()
            if params is None:
                params = current
            elif (current.nchannels, current.sampwidth, current.framerate) != (
                params.nchannels,
                params.sampwidth,
                params.framerate,
            ):
                raise ValueError("Cannot concatenate WAV files with different formats without ffmpeg.")
            frames.extend(handle.readframes(handle.getnframes()))
    assert params is not None
    with wave.open(str(dest), "w") as handle:
        handle.setparams(params)
        handle.writeframes(bytes(frames))
    return dest
