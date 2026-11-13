from __future__ import annotations

from pathlib import Path
from app.beats import median_duration, snap_cuts_to_words, split_text_with_stamps
from app.render import legacy_plan_fingerprint
from app.scriptsplit import split_script
from app.tts.base import WordTimestamp
from app.tts.kokoro_tokens import timestamps_from_kokoro_results
from app.tts.timestamps import estimate_word_times, tokenize_words
from tests.conftest import TINY_PNG
from tests.test_render import SCRIPT, _project


EXCERPT = Path(__file__).resolve().parents[1] / "config/samples/episode1-excerpt.md"


def _stamp_duration(project, total: float = 76.0) -> None:
    weights = [max(1, len(tokenize_words(scene.text))) for scene in project.scenes]
    mass = sum(weights) or 1
    for scene, weight in zip(project.scenes, weights):
        duration = total * weight / mass
        scene.duration = round(duration, 3)
        scene.timestamps = [item.to_dict() for item in estimate_word_times(scene.text, duration)]


def test_kokoro_token_offsets_accumulate(tmp_path, monkeypatch):
    from app.tts import kokoro_engine as ke

    class Tok:
        def __init__(self, text, start_ts, end_ts):
            self.text = text
            self.start_ts = start_ts
            self.end_ts = end_ts

    class Result:
        def __init__(self, audio, tokens):
            self.audio = audio
            self.tokens = tokens

    rate = 24000
    first = Result(
        audio=[0.01] * rate,  # 1.0 s
        tokens=[Tok("Rain ", 0.0, 0.3), Tok("needles.", 0.3, 0.8)],
    )
    second = Result(
        audio=[0.01] * (rate // 2),  # 0.5 s
        tokens=[Tok("Radio ", 0.0, 0.2), Tok("clicks.", 0.2, 0.45)],
    )

    class FakePipe:
        def __call__(self, text, voice=None, speed=1.0):
            return iter([first, second])

    ke._PIPELINES.clear()
    monkeypatch.setattr(ke, "create_kokoro_pipeline", lambda voice: FakePipe())
    monkeypatch.setattr(ke.KokoroEngine, "installed", lambda self: True)
    engine = ke.KokoroEngine()
    result = engine.synthesize("Rain needles. Radio clicks.", voice="am_fenrir", dest=tmp_path / "t.wav")
    assert result.extra.get("timing_source") == "kokoro_tokens"
    words = [item.word for item in result.timestamps]
    assert words[0].startswith("Rain")
    assert any(abs(item.start - 1.0) < 0.05 for item in result.timestamps)
    assert result.timestamps[-1].start >= 1.0
    direct = timestamps_from_kokoro_results([first, second], sample_rate=rate)
    assert direct[0].start == 0.0
    assert any(abs(item.start - 1.0) < 0.05 for item in direct)


def test_cut_times_match_word_starts():
    text = "The phone lights up now. A knock hits the door hard."
    stamps = [
        WordTimestamp("The", 0.00, 0.12),
        WordTimestamp("phone", 0.12, 0.40),
        WordTimestamp("lights", 0.40, 0.70),
        WordTimestamp("up", 0.70, 0.90),
        WordTimestamp("now.", 0.90, 1.20),
        WordTimestamp("A", 1.20, 1.30),
        WordTimestamp("knock", 1.30, 1.60),
        WordTimestamp("hits", 1.60, 1.90),
        WordTimestamp("the", 1.90, 2.05),
        WordTimestamp("door", 2.05, 2.40),
        WordTimestamp("hard.", 2.40, 2.80),
    ]
    beats = split_text_with_stamps(text, stamps, scene_id="s01")
    snap_cuts_to_words(beats, stamps)
    starts = [item.start for item in stamps]
    assert len(beats) >= 2
    for beat in beats:
        nearest = min(starts, key=lambda t: abs(t - beat.start))
        assert abs(beat.start - nearest) <= 0.2


def test_episode_excerpt_acceptance(montage_runtime):
    script = EXCERPT.read_text(encoding="utf-8")
    scenes = split_script(script)
    assert len(scenes) >= 3
    project = montage_runtime.montage.split_into_project("episode1-excerpt", script)
    _stamp_duration(project, 76.0)
    montage_runtime.montage.store.save(project)
    import asyncio

    result = asyncio.run(montage_runtime.montage.storyboard("episode1-excerpt", regenerate=True))
    beats = result["beats"]
    assert len(beats) >= 18
    from app.beats import Beat

    objs = [Beat.from_dict(b) for b in beats]
    med = median_duration(objs)
    assert 3.0 <= med <= 5.0, med
    assert all(not (b.duration > 8 and b.motion == "hold") for b in objs)
    phone = [b for b in objs if b.overlay and b.overlay.get("kind") == "phone_msg"]
    assert phone, "phone messages must be overlays"
    assert all("Apartment 3008" not in (b.prompt or "") for b in phone)
    hooks = [b for b in objs if b.is_hook]
    assert hooks
    assert all(b.duration <= 3.01 for b in hooks)


def test_old_projects_without_beats_keep_scene_plan(montage_runtime):
    project = _project(montage_runtime, name="legacy-plan")
    still = montage_runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="alley")
    project.scenes[0].asset_ids = [still.id]
    montage_runtime.montage.store.save(project)
    plan = montage_runtime.montage.renderer.build_plan(project, preview=False)
    finger = legacy_plan_fingerprint(plan)
    assert finger["beat_mode"] is False
    assert finger["music_gain"] == 0.35
    assert finger["intro"] == "NIGHT SHIFT"
    assert finger["outro"] == "Next week"
    assert all(shot["transition"] == "xfade" for shot in finger["shots"])
    assert all(shot["motion"] is None for shot in finger["shots"])
    assert any("zoompan" in " ".join(s["filters"]) for s in finger["shots"])
    result = montage_runtime.montage.render("legacy-plan", preview=False)
    commands = " ".join(" ".join(cmd) for cmd in result["plan"]["commands"])
    assert "xfade" in commands
    assert "min(zoom+0.0008,1.12)" in commands


def test_beat_render_uses_cuts_motion_overlay_sfx(montage_runtime):
    project = _project(montage_runtime, name="beat-cut")
    still = montage_runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="phone")
    _stamp_duration(project, 12.0)
    montage_runtime.montage.store.save(project)
    import asyncio

    asyncio.run(montage_runtime.montage.storyboard("beat-cut", regenerate=True))
    project = montage_runtime.montage.get_project("beat-cut")
    for scene in project.scenes:
        for beat in scene.beats:
            beat.asset_id = still.id
            beat.transition_in = "cut"
            if beat.overlay and beat.overlay.get("kind") == "phone_msg":
                beat.sfx = [{"id": "phone_buzz", "at_word": "lights", "gain_db": -6}]
    montage_runtime.montage.store.save(project)
    plan = montage_runtime.montage.renderer.build_plan(project, preview=True)
    assert plan.beat_mode is True
    assert plan.shots
    assert all((shot.transition or "cut") in {"cut", "dip_black", "fade", "whip", "match_cut"} for shot in plan.shots)
    assert any(shot.motion for shot in plan.shots)
    result = montage_runtime.montage.render("beat-cut", preview=True)
    blob = " ".join(" ".join(cmd) for cmd in result["plan"]["commands"])
    assert "-f concat" in blob or "concat=n=" in blob
    assert "loudnorm" in blob
    assert "I=-14" in blob
    assert "-shortest" not in blob
    assert any("adelay" in " ".join(cmd) or "amix" in " ".join(cmd) for cmd in result["plan"]["commands"])


def test_invalid_llm_json_falls_back(montage_runtime):
    async def bad(**_kwargs):
        return "this is not json {oops"

    montage_runtime.montage.llm.chat_fn = bad
    project = montage_runtime.montage.split_into_project("fallback-json", SCRIPT)
    _stamp_duration(project, 10.0)
    montage_runtime.montage.store.save(project)
    import asyncio

    result = asyncio.run(montage_runtime.montage.storyboard("fallback-json", regenerate=True))
    assert result["meta"]["source"] == "fallback"
    assert result["beats"]
    assert all(b.get("prompt") for b in result["beats"])


def test_hook_and_packaging_and_lint(montage_runtime):
    import asyncio

    project = montage_runtime.montage.split_into_project("hook-me", SCRIPT)
    _stamp_duration(project, 16.0)
    montage_runtime.montage.store.save(project)
    proposed = asyncio.run(
        montage_runtime.montage.hook_propose(
            "hook-me",
            title="Apartment 3008",
            thumbnail="phone nightstand dark",
        )
    )
    assert len(proposed["variants"]) == 3
    assert all(v["score"] >= 1 for v in proposed["variants"])
    applied = montage_runtime.montage.hook_apply("hook-me", 0)
    assert applied.scenes[0].id == "s00-hook"
    assert applied.scenes[0].beats
    assert applied.scenes[0].beats[0].overlay
    assert applied.scenes[0].beats[0].overlay["kind"] == "lower_third"
    assert all(b.duration <= 3.01 for b in applied.scenes[0].beats)
    pack = montage_runtime.montage.packaging("hook-me")
    assert "title" in pack and "checks" in pack
    lint = asyncio.run(montage_runtime.montage.review("hook-me", lint_only=True))
    assert "lint" in lint
    assert lint["lint_only"] is True


def test_frames_require_confirm(montage_client, montage_runtime):
    import asyncio

    project = montage_runtime.montage.split_into_project("need-stills", SCRIPT)
    project.image_model = "fake/image"
    project.image_provider = "fake-image"
    _stamp_duration(project, 10.0)
    montage_runtime.montage.store.save(project)
    asyncio.run(montage_runtime.montage.storyboard("need-stills", regenerate=True))
    estimate = montage_client.post("/api/montage/need-stills/frames/estimate", json={})
    assert estimate.status_code == 200
    blocked = montage_client.post("/api/montage/need-stills/frames", json={"confirm": False})
    assert blocked.status_code == 400
    assert "sk-or" not in blocked.text
    filled = montage_client.post("/api/montage/need-stills/frames", json={"confirm": True})
    assert filled.status_code == 200
    data = filled.json()
    assert data["filled"]


def test_storyboard_endpoint_redacts_keys(montage_client, montage_runtime):
    project = montage_runtime.montage.split_into_project("no-keys", SCRIPT)
    _stamp_duration(project, 8.0)
    montage_runtime.montage.store.save(project)
    response = montage_client.post("/api/montage/no-keys/storyboard", json={"regenerate": True})
    assert response.status_code == 200
    blob = response.text
    assert "sk-or-v1-" not in blob
    assert "Authorization" not in blob
    assert "Bearer " not in blob


def test_cli_lists_storyboard_hook_review(capsys):
    from app.cli import main

    assert main([]) == 0
    out = capsys.readouterr().out
    assert "storyboard" in out
    assert "hook" in out
    assert "review" in out
