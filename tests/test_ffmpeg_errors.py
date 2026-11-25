from __future__ import annotations

import shutil

import pytest

from app.errors import ValidationFailed


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_ffmpeg_error_shows_the_cause_not_the_banner(tmp_path):
    from app.ffmpeg_util import Ffmpeg

    with pytest.raises(ValidationFailed) as info:
        Ffmpeg().ffmpeg(["-i", str(tmp_path / "missing.mp4"), str(tmp_path / "out.mp4")])
    message = info.value.message
    assert "missing.mp4" in message and "No such file" in message
    assert "configuration:" not in message  # the build banner says nothing about what went wrong
