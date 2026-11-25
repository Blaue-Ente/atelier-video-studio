from __future__ import annotations

from pathlib import Path

from app.render import AUDIO_RATE, split_duration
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
    assert "aresample=48000" in blob
    assert "-shortest" not in blob
    assert "subtitles=" in blob
    assert "zoompan" in blob
    assert "sidechaincompress" not in blob


def test_render_keeps_only_the_finished_video(montage_runtime, fake_ffmpeg):
    """Per-shot clips and intermediate mixes are gigabytes for a few minutes of video."""
    project = _project(montage_runtime, name="tidy")
    still = montage_runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="alley")
    project.scenes[0].asset_ids = [still.id]
    montage_runtime.montage.store.save(project)
    montage_runtime.montage.narrate(project.name)
    work = montage_runtime.paths.render_dir / project.name / "final"
    work.mkdir(parents=True, exist_ok=True)
    (work / "my-notes.txt").write_text("keep me")  # not something the renderer made
    result = montage_runtime.montage.render(project.name, preview=False)
    left = sorted(p.name for p in work.iterdir())
    assert left == ["final.mp4", "my-notes.txt"], left
    assert Path(result["path"]).is_file()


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
    assert "duration=longest" in blob


def test_mix_covers_narration_and_resamples_48k(montage_runtime, fake_ffmpeg):
    project = _project(montage_runtime, name="cover-audio")
    still = montage_runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="alley")
    project.scenes[0].asset_ids = [still.id]
    montage_runtime.montage.store.save(project)
    montage_runtime.montage.narrate(project.name)
    original_probe = montage_runtime.ffmpeg.probe_duration

    def probe(path):
        p = Path(path)
        if p.suffix.lower() == ".wav":
            return 12.0
        return 10.0

    montage_runtime.ffmpeg.probe_duration = probe  # type: ignore[method-assign]
    try:
        result = montage_runtime.montage.render(project.name, preview=False)
    finally:
        montage_runtime.ffmpeg.probe_duration = original_probe  # type: ignore[method-assign]
    blob = " ".join(" ".join(cmd) for cmd in result["plan"]["commands"])
    assert "tpad=stop_mode=clone" in blob
    assert f"aresample={AUDIO_RATE}" in blob
    assert f"-ar {AUDIO_RATE}" in blob or f"-ar  {AUDIO_RATE}" in blob
    assert "-shortest" not in blob


def test_all_scene_assets_share_duration(montage_runtime):
    project = _project(montage_runtime, name="multi-still")
    first = montage_runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="a")
    second = montage_runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="b")
    project.scenes[0].duration = 6.0
    project.scenes[0].asset_ids = [first.id, second.id]
    montage_runtime.montage.store.save(project)
    plan = montage_runtime.montage.renderer.build_plan(project, preview=False)
    slices = [shot for shot in plan.shots if shot.scene_id.startswith(project.scenes[0].id)]
    assert len(slices) == 2
    assert {shot.asset_id for shot in slices} == {first.id, second.id}
    assert abs(sum(shot.duration for shot in slices) - 6.0) < 0.02
    assert split_duration(6.0, 2) == [3.0, 3.0]
