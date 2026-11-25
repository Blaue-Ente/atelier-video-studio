"""The audio mix of a beat render: narration, ducked music and sound effects."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

HAS_FFMPEG = shutil.which("ffmpeg") is not None


def _plan(tmp_path, *, with_music: bool):
    from app.render import RenderPlan

    narration = tmp_path / "narr.wav"
    music = tmp_path / "music.wav"
    sfx = tmp_path / "knock.wav"
    for path in (narration, music, sfx):
        path.write_bytes(b"x")
    return RenderPlan(width=320, height=180, fps=25, preview=True, aspect="16:9", shots=[], grade="none",
                      grain=False, burn_subs=False, duck=False, narration=str(narration),
                      music=str(music) if with_music else None, beat_mode=True,
                      sfx_cues=[{"path": str(sfx), "at": 1.0, "gain_db": -6}], music_stops=[(1.0, 1.5)])


def _filter_graph(runtime, tmp_path, *, with_music: bool) -> str:
    from app.ffmpeg_util import Ffmpeg
    from app.render import Renderer

    calls = []

    def runner(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    renderer = Renderer(runtime.paths, Ffmpeg(runner=runner), runtime.gallery)
    renderer._mix_audio_beats(_plan(tmp_path, with_music=with_music), tmp_path / "v.mp4", tmp_path / "out.mp4")
    argv = calls[-1]
    return argv[argv.index("-filter_complex") + 1]


@pytest.mark.parametrize("with_music", [True, False])
def test_every_filter_output_is_used_once(runtime, tmp_path, with_music):
    """ffmpeg refuses a graph whose labelled output feeds two filters ("matches no streams")."""
    graph = _filter_graph(runtime, tmp_path, with_music=with_music)
    for label in set(re.findall(r"\[([a-z]\w*)\]", graph)):
        assert graph.count(f"[{label}]") <= 2, f"[{label}] is consumed more than once in {graph}"


@pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg")
def test_real_mix_with_music_and_effects(runtime, tmp_path):
    from app.ffmpeg_util import Ffmpeg
    from app.render import Renderer

    def make(name, *args):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args, str(tmp_path / name)], check=True)
        return tmp_path / name

    plan = _plan(tmp_path, with_music=True)
    make("narr.wav", "-f", "lavfi", "-i", "sine=frequency=300:duration=2")
    make("music.wav", "-f", "lavfi", "-i", "sine=frequency=600:duration=3")
    make("knock.wav", "-f", "lavfi", "-i", "sine=frequency=900:duration=0.2")
    video = make("v.mp4", "-f", "lavfi", "-i", "color=c=black:s=320x180:d=2:r=25")
    out = tmp_path / "out.mp4"
    Renderer(runtime.paths, Ffmpeg(), runtime.gallery)._mix_audio_beats(plan, video, out)
    assert out.is_file() and out.stat().st_size > 0
