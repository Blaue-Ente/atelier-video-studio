"""Camera continuity: later beats of one camera in a scene reuse that camera's first still."""

from __future__ import annotations

import pytest

from app.beat_cast import camera_anchor, camera_first_order
from app.beats import Beat
from app.cast_refs import build_cast_references
from app.llm import BeatLLM
from app.projects import SceneState
from app.storyboard import SYSTEM, merge_llm_beats
from tests.conftest import TINY_PNG
from tests.test_beat_cast import _character, _make_project
from tests.test_cast_refs import _entity, _entry

CAM = "data:image/png;base64,CAMERA"
LOC = "data:image/png;base64,LOCATION"


def _beats():
    return [
        Beat(id="s1b1", text="a", camera=1),
        Beat(id="s1b2", text="b", camera=2),
        Beat(id="s1b3", text="c", camera=1),
        Beat(id="s2b1", text="d", camera=1),
        Beat(id="s2b2", text="e"),
    ]


def test_anchor_is_first_beat_of_same_scene_and_camera():
    beats = _beats()
    assert camera_anchor(beats, beats[2]) is beats[0]


def test_first_beat_of_a_camera_has_no_anchor():
    beats = _beats()
    assert camera_anchor(beats, beats[0]) is None
    assert camera_anchor(beats, beats[1]) is None


def test_anchor_does_not_cross_scenes_or_apply_without_camera():
    beats = _beats()
    assert camera_anchor(beats, beats[3]) is None  # camera 1 of scene 2 is its own first
    assert camera_anchor(beats, beats[4]) is None  # no camera


def test_camera_first_order_puts_anchors_first_per_scene():
    beats = [
        Beat(id="s1b1", text="", camera=1),
        Beat(id="s1b2", text="", camera=2),
        Beat(id="s1b3", text="", camera=1),
        Beat(id="s1b4", text="", camera=2),
        Beat(id="s2b1", text="", camera=None),
        Beat(id="s2b2", text="", camera=3),
    ]
    ordered = [b.id for b in camera_first_order(beats)]
    # anchors (first of each camera) come before the rest within a scene; scenes keep their order
    assert ordered == ["s1b1", "s1b2", "s1b3", "s1b4", "s2b2", "s2b1"]


def test_camera_first_order_moves_a_late_anchor_ahead_of_plain_beats():
    beats = [
        Beat(id="s1b1", text=""),
        Beat(id="s1b2", text="", camera=1),
        Beat(id="s1b3", text="", camera=1),
    ]
    assert [b.id for b in camera_first_order(beats)] == ["s1b2", "s1b1", "s1b3"]


@pytest.fixture
def chars(tmp_path):
    return {
        "axiom": _entity(tmp_path, "axiom", "AXIOM", [("front", "default")], identity="grey robot"),
        "wren": _entity(tmp_path, "wren", "WREN", [("front", "default")], identity="small courier"),
    }


def test_camera_is_dropped_at_limit_2_with_two_characters(chars):
    refs = build_cast_references(
        [_entry("axiom"), _entry("wren")], chars, location_image=None, limit=2, camera_image=CAM
    )
    assert len(refs.images) == 2 and CAM not in refs.images
    assert refs.trimmed and "Same camera" not in refs.prompt


def test_camera_is_image_3_at_limit_3_and_takes_the_location_slot(chars):
    refs = build_cast_references(
        [_entry("axiom"), _entry("wren")], chars, location_image=LOC, limit=3, camera_image=CAM
    )
    assert refs.images[2] == CAM and LOC not in refs.images
    assert "Same camera as image 3: keep the background, layout and light." in refs.prompt
    assert "Background and light" not in refs.prompt
    assert refs.trimmed  # the location was dropped


def test_camera_and_location_both_fit_at_limit_4(chars):
    refs = build_cast_references(
        [_entry("axiom"), _entry("wren")], chars, location_image=LOC, limit=4, camera_image=CAM
    )
    assert refs.images[2:] == [CAM, LOC] and not refs.trimmed
    assert "Same camera as image 3" in refs.prompt and "Background and light as in image 4" in refs.prompt


def test_camera_never_costs_a_character_a_slot(chars):
    refs = build_cast_references([_entry("axiom")], chars, location_image=None, limit=1, camera_image=CAM)
    assert len(refs.images) == 1 and refs.text_only == [] and refs.trimmed


def test_no_camera_image_changes_nothing(chars):
    a = build_cast_references([_entry("axiom")], chars, location_image=LOC, limit=4)
    b = build_cast_references([_entry("axiom")], chars, location_image=LOC, limit=4, camera_image=None)
    assert a == b


def test_beat_camera_round_trips_and_old_beats_load():
    assert Beat.from_dict({"id": "s1b1", "camera": 2}).camera == 2
    assert Beat.from_dict({"id": "s1b1"}).camera is None
    assert Beat.from_dict({"id": "s1b1", "camera": "x"}).camera is None
    assert Beat(id="s1b1", text="", camera=3).to_dict()["camera"] == 3


def test_llm_camera_coerces_and_merges_only_ints():
    assert BeatLLM(id="s1b1", camera="left").camera is None
    assert BeatLLM(id="s1b1", camera=True).camera is None
    assert BeatLLM(id="s1b1", camera=2).camera == 2
    beat = Beat(id="s1b1", text="Hi.", camera=1)
    merge_llm_beats([beat], [BeatLLM(id="s1b1", camera=None)])
    assert beat.camera == 1
    merge_llm_beats([beat], [BeatLLM(id="s1b1", camera=2)])
    assert beat.camera == 2


def test_storyboard_prompt_asks_for_camera():
    assert "camera" in SYSTEM


@pytest.fixture
def cam_runtime(montage_runtime):
    _character(montage_runtime, "axiom", "tall robot", {"identity": "a tall silver robot"})
    return montage_runtime


def _entry_cast(cid="axiom"):
    return {"id": cid, "view": "three_quarter", "outfit": "default", "position": ""}


def _project(rt, name, beats):
    m = rt.montage
    project = _make_project(rt, name, cast=["axiom"])
    project.image_provider, project.image_model = "comfyui", "flux2-klein-4b"
    project.scenes = [SceneState(id="s1", title="One", text="Hi.", beats=beats)]
    m.store.save(project)
    return m.store.load(name)


def test_payload_carries_camera_asset_only_when_anchor_has_a_still(cam_runtime):
    m = cam_runtime.montage
    first = Beat(id="s1b1", text="a", prompt="p1", camera=1, cast=[_entry_cast()])
    second = Beat(id="s1b2", text="b", prompt="p2", camera=1, cast=[_entry_cast()])
    project = _project(cam_runtime, "cam1", [first, second])
    first, second = project.scenes[0].beats
    assert "camera_asset_id" not in m._beat_image_payload(project, second)
    first.asset_id = "asset-1"
    assert m._beat_image_payload(project, second)["camera_asset_id"] == "asset-1"
    assert "camera_asset_id" not in m._beat_image_payload(project, first)


def test_payload_without_cast_never_has_camera_asset(cam_runtime):
    m = cam_runtime.montage
    first = Beat(id="s1b1", text="a", prompt="p1", camera=1, asset_id="asset-1")
    second = Beat(id="s1b2", text="b", prompt="p2", camera=1)
    project = _project(cam_runtime, "cam2", [first, second])
    second = project.scenes[0].beats[1]
    assert "camera_asset_id" not in m._beat_image_payload(project, second)


async def test_generation_makes_camera_first_beats_first_and_passes_the_still(cam_runtime, monkeypatch):
    m = cam_runtime.montage
    beats = [
        Beat(id="s1b1", text="a", prompt="plain", cast=[_entry_cast()]),
        Beat(id="s1b2", text="b", prompt="cam first", camera=1, cast=[_entry_cast()]),
        Beat(id="s1b3", text="c", prompt="cam later", camera=1, cast=[_entry_cast()]),
    ]
    _project(cam_runtime, "cam3", beats)
    seen = []

    async def fake_generate(payload):
        seen.append((payload["prompt"], payload.get("camera_asset_id")))
        return {"assets": [{"id": f"a-{payload['prompt'].replace(' ', '-')}"}], "actual_cost": 0.0}

    async def fake_prepare(payload):
        from app.schemas import CostEstimate
        return None, None, CostEstimate(known=True, amount_usd=0.0)

    monkeypatch.setattr(m.images, "generate", fake_generate)
    monkeypatch.setattr(m.images, "prepare", fake_prepare)
    await m.generate_beat_frames("cam3", confirm=True, candidates=1)
    assert [p for p, _ in seen] == ["cam first", "plain", "cam later"]
    assert seen[0][1] is None and seen[1][1] is None
    assert seen[2][1] == "a-cam-first"


async def test_prepare_turns_the_camera_asset_into_a_reference_image(cam_runtime):
    rt = cam_runtime
    still = rt.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="cam")
    payload = {
        "provider": "comfyui",
        "model": "flux2-klein-4b",
        "prompt": "the next shot",
        "project": "cam4",
        "cast": [_entry_cast()],
    }
    base, _model, _cost = await rt.image_service.prepare(payload)
    with_cam, _model, _cost = await rt.image_service.prepare({**payload, "camera_asset_id": still.id})
    assert len(base.input_images) == 1
    assert len(with_cam.input_images) == 2  # limit 2: the character plus the camera still
    assert with_cam.input_images[1] == rt.gallery.data_url(rt.gallery.get(still.id))
    assert "Same camera as image 2" in with_cam.prompt


async def test_prepare_ignores_camera_asset_without_cast(cam_runtime):
    rt = cam_runtime
    still = rt.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="cam")
    payload = {"provider": "comfyui", "model": "flux2-klein-4b", "prompt": "x", "project": "cam5"}
    base, _m, _c = await rt.image_service.prepare(payload)
    other, _m, _c = await rt.image_service.prepare({**payload, "camera_asset_id": still.id})
    assert other.input_images == base.input_images and other.prompt == base.prompt


def test_anchor_skips_a_reusing_first_beat():
    """First run: the reusing beat has no still; re-run: its asset came from another scene. Neither is an anchor."""
    beats = [
        Beat(id="s1b1", text="a", camera=1, reuse_of="s0b9", asset_id="from-another-scene"),
        Beat(id="s1b2", text="b", camera=1),
        Beat(id="s1b3", text="c", camera=1),
    ]
    assert camera_anchor(beats, beats[1]) is None  # the first generated beat of the camera is its own anchor
    assert camera_anchor(beats, beats[2]) is beats[1]


def test_anchor_none_when_only_reusing_beats_precede():
    beats = [Beat(id="s1b1", text="a", camera=1, reuse_of="s0b9", asset_id="x"), Beat(id="s1b2", text="b", camera=1)]
    assert camera_anchor(beats, beats[1]) is None
