from __future__ import annotations

from pathlib import Path

from tests.conftest import TINY_PNG


SCRIPT = """## Alley
Rain needles the brick. EJ Bailey waits under the awning and counts the taxis that do not stop.

## Dispatch
The radio clicks twice. A job uptown, cash only, no questions.
"""


def _project(rt, name="night-shift"):
    project = rt.montage.split_into_project(name, SCRIPT)
    project.engine = "kokoro"
    project.voice = "am_fenrir"
    project.grade = "steel_blue_night"
    project.grain = True
    project.burn_subs = True
    project.watermark = "atelier"
    project.intro_text = "NIGHT SHIFT"
    project.outro_text = "Next week"
    return rt.montage.store.save(project)


def test_ken_burns_and_grade_in_plan(montage_runtime):
    project = _project(montage_runtime)
    still = montage_runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="alley")
    project.scenes[0].asset_ids = [still.id]
    montage_runtime.montage.store.save(project)
    plan = montage_runtime.montage.renderer.build_plan(project, preview=False)
    assert plan.width == 1920
    assert plan.height == 1080
    assert plan.shots[0].kind == "image"
    assert any("zoompan" in f for f in plan.shots[0].filters)
    assert any("colorbalance" in f or "eq=" in f for f in plan.shots[0].filters)
    assert any("noise=" in f for f in plan.shots[0].filters)


def test_shorts_and_preview_sizes(montage_runtime):
    project = _project(montage_runtime)
    preview = montage_runtime.montage.renderer.build_plan(project, preview=True)
    assert preview.width == 640
    assert preview.height == 360
    shorts = montage_runtime.montage.renderer.build_plan(project, preview=False, shorts=True)
    assert shorts.width == 1080
    assert shorts.height == 1920
    assert shorts.aspect == "9:16"


def test_final_render_uses_xfade_loudnorm_subs(montage_runtime, fake_ffmpeg):
    project = _project(montage_runtime)
    still = montage_runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="alley")
    project.scenes[0].asset_ids = [still.id]
    montage_runtime.montage.store.save(project)
    montage_runtime.montage.narrate(project.name)
    result = montage_runtime.montage.render(project.name, preview=False)
    path = Path(result["path"])
    assert path.is_file()
    assert path.read_bytes() == b"fake-mp4-bytes"
    blob = " ".join(" ".join(cmd) for cmd in result["plan"]["commands"])
    assert "xfade" in blob
    assert "loudnorm" in blob
    assert "I=-14" in blob
    assert "subtitles=" in blob
    assert "zoompan" in blob
    assert "sidechaincompress" not in blob


def test_music_ducking(montage_runtime):
    from app.wavutil import write_tone_wav

    project = _project(montage_runtime, name="with-music")
    music_path = montage_runtime.paths.assets_dir / "bed.wav"
    write_tone_wav(music_path, 3.0, hz=80)
    music = montage_runtime.gallery.ingest_path(music_path, kind="audio", title="bed")
    project.music_asset_id = music.id
    montage_runtime.montage.store.save(project)
    montage_runtime.montage.narrate(project.name)
    result = montage_runtime.montage.render(project.name, preview=True)
    blob = " ".join(" ".join(cmd) for cmd in result["plan"]["commands"])
    assert "sidechaincompress" in blob
    assert result["plan"]["duck"] is True
    assert result["plan"]["preview"] is True
