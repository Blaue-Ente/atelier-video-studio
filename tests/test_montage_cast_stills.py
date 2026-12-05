"""Montage stills carry the beat cast; legacy hero-only projects keep today's payload."""

from __future__ import annotations

import pytest

from app.beats import Beat
from app.montage import NEGATIVE_STILL
from app.projects import SceneState
from tests.test_beat_cast import _character, _make_project


@pytest.fixture
def cast_runtime(montage_runtime):
    _character(montage_runtime, "axiom", "tall robot", {"identity": "a tall silver robot"})
    _character(montage_runtime, "wren", "young courier", {"identity": "a young courier"})
    return montage_runtime


def _with_beats(m, project, beats):
    project.scenes = [SceneState(id="s1", title="One", text="Hi.", beats=beats)]
    m.store.save(project)
    return project


def _entry(cid, view="three_quarter", position=""):
    return {"id": cid, "view": view, "outfit": "default", "position": position}


def test_legacy_hero_payload_is_unchanged(cast_runtime):
    m = cast_runtime.montage
    project = _make_project(cast_runtime, "legacy", hero="axiom")
    project.image_provider, project.image_model = "comfyui", "flux2-klein-4b"
    assert project.cast == []
    beat = Beat(id="s1b1", text="Hi.", prompt="AXIOM at the bench", subject=["AXIOM"])
    # Exactly what the payload was before the beat cast existed.
    assert m._beat_image_payload(project, beat) == {
        "provider": "comfyui",
        "model": "flux2-klein-4b",
        "prompt": "AXIOM at the bench",
        "negative_prompt": NEGATIVE_STILL,
        "negative_prompt_optional": True,
        "n": 1,
        "aspect_ratio": project.aspect or "16:9",
        "project": "legacy",
        "character_id": "axiom",
        "style_id": project.style_id,
        "reference_asset_ids": [],
    }
    other = Beat(id="s1b2", text="Hi.", prompt="a street", subject=["Wren"])
    payload = m._beat_image_payload(project, other)
    assert payload["character_id"] is None and "cast" not in payload


def test_cast_beat_sends_cast(cast_runtime):
    m = cast_runtime.montage
    project = _make_project(cast_runtime, "cast", cast=["axiom", "wren"])
    beat = Beat(id="s1b1", text="Hi.", prompt="both at the bench", subject=["AXIOM", "WREN"],
                cast=[_entry("axiom", position="left"), _entry("wren", position="right")])
    payload = m._beat_image_payload(project, beat)
    assert [e["id"] for e in payload["cast"]] == ["axiom", "wren"]
    assert payload["character_id"] is None


def test_beat_without_visible_cast_sends_no_character(cast_runtime):
    m = cast_runtime.montage
    project = _make_project(cast_runtime, "empty", cast=["axiom", "wren"])
    beat = Beat(id="s1b1", text="Hi.", prompt="an empty street", subject=[])
    payload = m._beat_image_payload(project, beat)
    assert payload["character_id"] is None
    assert not payload.get("cast")


async def test_video_payload_uses_first_cast_member(cast_runtime, monkeypatch):
    m = cast_runtime.montage
    project = _make_project(cast_runtime, "vid", cast=["axiom", "wren"])
    project.image_provider, project.image_model = "comfyui", "flux2-klein-4b"
    project.video_provider, project.video_model = "fake", "fake/demo"
    _with_beats(m, project, [Beat(id="b1", text="Hi.", prompt="two at once", subject=["WREN"],
                                  cast=[_entry("wren"), _entry("axiom")])])
    seen = []

    async def fake_prepare(payload):
        seen.append(payload)
        raise RuntimeError("stop")

    monkeypatch.setattr(m.jobs, "prepare_request", fake_prepare)
    with pytest.raises(RuntimeError):
        await m.estimate_beat_frames("vid", animate=True)
    assert seen[0]["character_id"] == "wren"


async def test_trimmed_refs_flag_the_beat(cast_runtime, monkeypatch):
    m = cast_runtime.montage
    project = _make_project(cast_runtime, "trim", cast=["axiom", "wren"])
    project.image_provider, project.image_model = "comfyui", "flux2-klein-4b"
    _with_beats(m, project, [
        Beat(id="b1", text="one", prompt="first still", cast=[_entry("axiom"), _entry("wren")]),
        Beat(id="b2", text="two", prompt="second still", cast=[_entry("axiom"), _entry("wren")]),
    ])

    async def fake_generate(payload):
        return {"assets": [{"id": f"a-{payload['prompt'][:6]}"}], "actual_cost": 0.0,
                "refs_trimmed": payload["prompt"] == "first still"}

    monkeypatch.setattr(m.images, "generate", fake_generate)
    await m.generate_beat_frames("trim", confirm=True)
    saved = [b for s in m.store.load("trim").scenes for b in s.beats]
    assert saved[0].flags.count("refs_trimmed") == 1
    assert "refs_trimmed" not in saved[1].flags


async def test_stale_refs_trimmed_flag_clears_when_stills_are_made_without_trimming(cast_runtime, monkeypatch):
    m = cast_runtime.montage
    project = _make_project(cast_runtime, "stale", cast=["axiom", "wren"])
    project.image_provider, project.image_model = "fake-image", "fake/image"
    _with_beats(m, project, [
        Beat(id="b1", text="one", prompt="first still", cast=[_entry("axiom"), _entry("wren")], flags=["refs_trimmed", "cast_unknown"]),
    ])

    async def fake_generate(payload):
        return {"assets": [{"id": "fresh"}], "actual_cost": 0.0, "refs_trimmed": False}

    monkeypatch.setattr(m.images, "generate", fake_generate)
    await m.generate_beat_frames("stale", confirm=True)
    beat = m.store.load("stale").scenes[0].beats[0]
    assert beat.asset_id == "fresh" and beat.flags == ["cast_unknown"]
    project = m.store.load("stale")
    project.scenes[0].beats[0].flags = ["refs_trimmed"]
    m.store.save(project)
    result = await m.generate_beat_still("stale", "b1", provider="fake-image", model="fake/image", confirm=True)
    assert result["asset_id"] == "fresh"
    assert "refs_trimmed" not in m.store.load("stale").scenes[0].beats[0].flags


def test_ui_shows_a_note_for_trimmed_and_unknown_cast_flags(montage_client):
    js = montage_client.get("/static/app.js").text
    assert "Не всички герои/фонът са подадени като снимка (лимит на модела)." in js
    assert "Сценарият посочи непознат герой." in js


async def test_video_character_id_for_a_legacy_hero_project(cast_runtime, monkeypatch):
    """Hero-only project: a beat naming the hero animates with the hero; a beat naming someone else with nobody."""
    m = cast_runtime.montage
    project = _make_project(cast_runtime, "vidlegacy", hero="axiom")
    project.image_provider, project.image_model = "comfyui", "flux2-klein-4b"
    project.video_provider, project.video_model = "fake", "fake/demo"
    assert project.cast == []
    _with_beats(m, project, [
        Beat(id="b1", text="Hi.", prompt="the hero", subject=["AXIOM"]),
        Beat(id="b2", text="Bye.", prompt="someone else", subject=["Wren"]),
    ])
    seen = {}

    async def lenient_prepare(payload):
        seen[payload["prompt"]] = payload["character_id"]
        from app.schemas import CostEstimate

        return None, None, CostEstimate(known=True, amount_usd=0.0)

    monkeypatch.setattr(m.jobs, "prepare_request", lenient_prepare)
    await m.estimate_beat_frames("vidlegacy", animate=True)
    assert seen == {"the hero": "axiom", "someone else": None}
