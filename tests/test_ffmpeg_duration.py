from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.ffmpeg_util import Ffmpeg


def _probe_runner(payload: dict):
    def run(argv):
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")

    return run


def test_clip_length_is_the_picture_when_the_audio_track_runs_longer():
    # Modal LTX (Dec 2026): 5.04 s of video with a 10.02 s AAC track; the file reports 10.02 s.
    ff = Ffmpeg(runner=_probe_runner({
        "format": {"duration": "10.020000"},
        "streams": [
            {"codec_type": "video", "duration": "5.041667"},
            {"codec_type": "audio", "duration": "10.020000"},
        ],
    }))
    assert ff.probe_duration(Path("clip.mp4")) == 5.041667


def test_audio_only_file_keeps_the_file_length():
    ff = Ffmpeg(runner=_probe_runner({
        "format": {"duration": "183.4"},
        "streams": [{"codec_type": "audio", "duration": "183.4"}],
    }))
    assert ff.probe_duration(Path("song.mp3")) == 183.4


def test_video_stream_without_its_own_length_falls_back_to_the_file_length():
    # WebM/Matroska often carry no per-stream duration.
    ff = Ffmpeg(runner=_probe_runner({
        "format": {"duration": "4.2"},
        "streams": [{"codec_type": "video"}, {"codec_type": "audio"}],
    }))
    assert ff.probe_duration(Path("overlay.webm")) == 4.2


def test_cover_art_is_not_taken_for_the_picture():
    # An mp3 with an embedded cover image has a one-frame "video" stream.
    ff = Ffmpeg(runner=_probe_runner({
        "format": {"duration": "200.0"},
        "streams": [
            {"codec_type": "audio", "duration": "200.0"},
            {"codec_type": "video", "duration": "0.04", "disposition": {"attached_pic": 1}},
        ],
    }))
    assert ff.probe_duration(Path("song.mp3")) == 200.0


def test_non_numeric_stream_length_falls_back_to_the_file_length():
    ff = Ffmpeg(runner=_probe_runner({
        "format": {"duration": "7.5"},
        "streams": [{"codec_type": "video", "duration": "N/A"}, {"codec_type": "audio", "duration": "7.5"}],
    }))
    assert ff.probe_duration(Path("clip.webm")) == 7.5


def test_a_later_video_stream_is_used_when_the_first_has_no_number():
    ff = Ffmpeg(runner=_probe_runner({
        "format": {"duration": "9.0"},
        "streams": [{"codec_type": "video", "duration": "N/A"}, {"codec_type": "video", "duration": "3.25"}],
    }))
    assert ff.probe_duration(Path("clip.mkv")) == 3.25
