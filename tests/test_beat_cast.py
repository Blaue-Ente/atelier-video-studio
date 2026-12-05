"""Per-beat cast: who is visible, from which side, in which outfit."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.beat_cast import beat_cast, default_view, hero_name_set, legacy_cast, normalize_beat_cast
from app.beats import Beat
from app.llm import BeatLLM
from app.storyboard import build_storyboard, cast_block
from tests.conftest import TINY_PNG
from tests.test_storyboard import _stamp_duration

PNG_URL = "data:image/png;base64," + __import__("base64").b64encode(TINY_PNG).decode()
SCRIPT = "WREN walked into the shop. AXIOM waited by the door.\n\nThe lights went out."


@pytest.mark.parametrize(
    "shot,nearest,view",
    [
        ("close", True, "closeup"),
        ("extreme_close", False, "closeup"),
        ("reaction", True, "closeup"),
        ("over_shoulder", True, "back"),
        ("over_shoulder", False, "three_quarter"),
        ("silhouette", True, "side"),
        ("wide", True, "three_quarter"),
    ],
)
def test_default_view(shot, nearest, view):
    assert default_view(shot, nearest=nearest) == view


def _norm(beat, **kw):
    args = dict(cast_ids=["axiom"], wardrobe={}, outfits_by_id={"axiom": {"default"}}, scene_id="s1")
    args.update(kw)
    normalize_beat_cast(beat, **args)


def test_unknown_cast_id_is_dropped_and_flagged():
    beat = Beat(id="s1b1", text="", cast=[{"id": "ghost", "view": "front", "outfit": "default"}])
    _norm(beat)
    assert beat.cast == [] and "cast_unknown" in beat.flags


def test_known_entry_is_kept_and_no_flag():
    beat = Beat(id="s1b1", text="", cast=[{"id": "axiom", "view": "side", "outfit": "default", "position": "left"}])
    _norm(beat)
    assert beat.cast == [{"id": "axiom", "view": "side", "outfit": "default", "position": "left"}]
    assert beat.flags == []


def test_unknown_view_and_outfit_fall_back():
    beat = Beat(
        id="s1b1", text="", shot_type="close", cast=[{"id": "axiom", "view": "profile", "outfit": "tux"}]
    )
    _norm(beat, wardrobe={"s1": {"axiom": "apron"}}, outfits_by_id={"axiom": {"default", "apron"}})
    assert beat.cast[0]["view"] == "closeup"
    assert beat.cast[0]["outfit"] == "apron"
    assert beat.cast[0]["position"] == ""


def test_unknown_outfit_without_wardrobe_is_default():
    beat = Beat(id="s2b1", text="", cast=[{"id": "axiom", "view": "front", "outfit": "tux"}])
    _norm(beat, wardrobe={"s1": {"axiom": "apron"}}, scene_id="s2")
    assert beat.cast[0]["outfit"] == "default"


def test_view_any_and_empty_become_default_and_first_entry_is_nearest():
    beat = Beat(
        id="s1b1",
        text="",
        shot_type="over_shoulder",
        cast=[{"id": "axiom", "view": "any"}, {"id": "wren", "view": ""}],
    )
    _norm(beat, cast_ids=["axiom", "wren"], outfits_by_id={"axiom": {"default"}, "wren": {"default"}})
    assert [e["view"] for e in beat.cast] == ["back", "three_quarter"]


def test_dropped_first_entry_does_not_count_as_nearest():
    beat = Beat(
        id="s1b1",
        text="",
        shot_type="over_shoulder",
        cast=[{"id": "ghost"}, {"id": "axiom"}],
    )
    _norm(beat)
    assert beat.cast[0]["view"] == "back"
    assert "cast_unknown" in beat.flags


def test_duplicate_ids_and_junk_items_do_not_raise():
    beat = Beat(id="s1b1", text="", cast=[{"id": "axiom"}, {"id": "AXIOM"}, "axiom", None, {"view": "front"}])
    _norm(beat)
    assert [e["id"] for e in beat.cast] == ["axiom"]


def test_legacy_subject_maps_to_one_entry():
    beat = Beat(id="s1b1", text="Something happened.", subject=["AXIOM"])
    assert legacy_cast(beat, "axiom", hero_name_set("axiom", "Axiom Unit")) == [
        {"id": "axiom", "view": "three_quarter", "outfit": "default", "position": ""}
    ]


def test_legacy_line_naming_the_hero_counts_when_someone_is_on_screen():
    beat = Beat(id="s1b1", text="Axiom turned around.", subject=["a figure"])
    assert [e["id"] for e in legacy_cast(beat, "axiom", {"axiom"})] == ["axiom"]


def test_legacy_beat_without_hero_has_no_cast():
    assert legacy_cast(Beat(id="s1b1", text="Axiom.", subject=[]), "axiom", {"axiom"}) == []
    assert legacy_cast(Beat(id="s1b1", text="x", subject=["WREN"]), "axiom", {"axiom"}) == []
    assert legacy_cast(Beat(id="s1b1", text="x", subject=["AXIOM"]), "", {"axiom"}) == []


def _character(rt, cid, description="a pilot", profile=None):
    rt.consistency.save_character(
        {"id": cid, "name": cid.title(), "description": description, "profile": profile or {}}
    )
    rt.consistency.add_image("character", cid, PNG_URL)


@pytest.fixture
def cast_runtime(montage_runtime):
    _character(montage_runtime, "axiom", "tall robot", {"identity": "a tall silver robot", "outfits": {"coat": "a grey coat"}})
    _character(montage_runtime, "wren", "young courier", {"identity": "a young courier"})
    return montage_runtime


def _make_project(rt, name, *, cast=None, hero=None):
    montage = rt.montage
    project = montage.split_into_project(name, SCRIPT)
    _stamp_duration(project, 10.0)
    montage.store.save(project)
    if hero:
        montage.lock_hero(name, hero)
    if cast:
        montage.set_cast(name, cast)
    return montage.get_project(name)


def test_beat_cast_returns_beat_cast_for_cast_projects(cast_runtime):
    project = _make_project(cast_runtime, "bc1", cast=["axiom", "wren"])
    beat = Beat(id="s1b1", text="x", subject=["AXIOM"], cast=[{"id": "wren", "view": "front", "outfit": "default", "position": ""}])
    assert beat_cast(project, beat, cast_runtime.consistency) == beat.cast


def test_beat_cast_legacy_hero_project_uses_subject(cast_runtime):
    project = _make_project(cast_runtime, "bc2", hero="axiom")
    assert project.cast == []
    beat = Beat(id="s1b1", text="x", subject=["Axiom"])
    assert [e["id"] for e in beat_cast(project, beat, cast_runtime.consistency)] == ["axiom"]
    assert beat_cast(project, Beat(id="s1b2", text="x", subject=["Wren"]), cast_runtime.consistency) == []


def test_beat_cast_stored_entry_wins_in_hero_only_project(cast_runtime):
    project = _make_project(cast_runtime, "bc5", hero="axiom")
    entry = {"id": "axiom", "view": "closeup", "outfit": "coat", "position": "left"}
    beat = Beat(id="s1b1", text="x", subject=["Axiom"], cast=[entry])
    assert beat_cast(project, beat, cast_runtime.consistency) == [entry]


def test_merge_keeps_existing_cast_when_patch_has_none():
    from app.storyboard import merge_llm_beats

    entry = {"id": "axiom", "view": "side", "outfit": "default", "position": ""}
    beat = Beat(id="s1b1", text="Hello there.", cast=[entry])
    merge_llm_beats([beat], [BeatLLM(id="s1b1", shot_type="wide")])
    assert beat.cast == [entry]
    merge_llm_beats([beat], [BeatLLM(id="s1b1", cast=[{"id": "wren"}])])
    assert beat.cast == [{"id": "wren"}]


def test_beat_cast_without_hero_or_cast_is_empty(cast_runtime):
    project = _make_project(cast_runtime, "bc3")
    assert beat_cast(project, Beat(id="s1b1", text="x", subject=["AXIOM"]), cast_runtime.consistency) == []


def test_beat_cast_with_deleted_hero_is_empty(cast_runtime):
    project = _make_project(cast_runtime, "bc4", hero="axiom")
    project.character_id = "gone"
    assert beat_cast(project, Beat(id="s1b1", text="x", subject=["gone"]), cast_runtime.consistency) == []


def test_old_beats_json_without_cast_loads():
    beat = Beat.from_dict({"id": "s1b1", "text": "hi"})
    assert beat.cast == []
    assert Beat.from_dict({"id": "s1b1", "text": "hi", "cast": "nonsense"}).cast == []
    assert Beat.from_dict({"id": "s1b1", "cast": [{"id": "a"}, 3]}).cast == [{"id": "a"}]


def test_beat_llm_cast_is_lenient():
    assert BeatLLM(id="b", cast="wren").cast == []
    assert BeatLLM(id="b", cast=[{"id": "wren"}, "axiom", None]).cast == [{"id": "wren"}]


def test_cast_block_lists_members(cast_runtime):
    project = _make_project(cast_runtime, "cb1", cast=["axiom", "wren"])
    block = cast_block(project, cast_runtime.consistency)
    assert "- wren (Wren): a young courier; outfits: default" in block
    assert "- axiom (Axiom): a tall silver robot; outfits: default, coat" in block


def test_cast_block_is_empty_without_cast_or_hero(cast_runtime):
    assert cast_block(_make_project(cast_runtime, "cb2"), cast_runtime.consistency) == ""


def test_cast_block_lists_the_hero_of_a_hero_only_project(cast_runtime):
    project = _make_project(cast_runtime, "cb3", hero="axiom")
    assert cast_block(project, cast_runtime.consistency) == (
        "- axiom (Axiom): a tall silver robot; outfits: default, coat"
    )


def _run(rt, name, answer):
    seen = {}

    async def chat(**kwargs):
        seen.update(kwargs)
        return json.dumps(answer(kwargs))

    rt.montage.llm.chat_fn = chat
    project = rt.montage.get_project(name)
    project, _meta = asyncio.run(build_storyboard(project, rt.montage.llm, regenerate=True, consistency=rt.consistency))
    rt.montage.store.save(project)
    return seen, project


def test_storyboard_prompt_lists_the_cast(cast_runtime):
    _make_project(cast_runtime, "sb1", cast=["axiom", "wren"])
    project = cast_runtime.montage.get_project("sb1")
    captured = {}

    async def chat(**kwargs):
        captured.update(kwargs)
        return "not json"

    cast_runtime.montage.llm.chat_fn = chat
    asyncio.run(build_storyboard(project, cast_runtime.montage.llm, regenerate=True, consistency=cast_runtime.consistency))
    assert "- wren (Wren):" in captured["user"]
    assert "`cast`" in captured["system"] and "bible.wardrobe" in captured["system"]


def test_storyboard_prompt_unchanged_without_cast_or_hero(cast_runtime):
    # Deliberately changed from "hero-only": a hero-only project now lists its hero (see the next test).
    _make_project(cast_runtime, "sb2")
    captured = {}

    async def chat(**kwargs):
        captured.update(kwargs)
        return "not json"

    cast_runtime.montage.llm.chat_fn = chat
    project = cast_runtime.montage.get_project("sb2")
    asyncio.run(build_storyboard(project, cast_runtime.montage.llm, regenerate=True, consistency=cast_runtime.consistency))
    assert "Cast:" not in captured["user"]


def test_storyboard_prompt_lists_the_hero_of_a_hero_only_project(cast_runtime):
    _make_project(cast_runtime, "sb2h", hero="axiom")
    captured = {}

    async def chat(**kwargs):
        captured.update(kwargs)
        return "not json"

    cast_runtime.montage.llm.chat_fn = chat
    project = cast_runtime.montage.get_project("sb2h")
    asyncio.run(build_storyboard(project, cast_runtime.montage.llm, regenerate=True, consistency=cast_runtime.consistency))
    assert "Cast:" + chr(10) + "- axiom (Axiom):" in captured["user"]


def test_storyboard_keeps_and_normalizes_llm_beat_cast(cast_runtime):
    _make_project(cast_runtime, "sb3", cast=["axiom", "wren"])

    def answer(kwargs):
        payload = json.loads(kwargs["user"].split("\n\nCast:")[0])
        first, second = payload["beats"][0]["id"], payload["beats"][1]["id"]
        return {
            "beats": [
                {
                    "id": first,
                    "shot_type": "close",
                    "subject": ["WREN"],
                    "cast": [{"id": "wren", "view": "profile", "outfit": "tux", "position": "left"}],
                },
                {"id": second, "cast": [{"id": "ghost", "view": "front"}, {"id": "axiom", "view": "back", "outfit": "coat"}]},
            ],
            "bible": {"wardrobe": {"s1": {"wren": "default", "axiom": "coat"}}},
        }

    _, project = _run(cast_runtime, "sb3", answer)
    beats = [b for scene in project.scenes for b in scene.beats]
    assert beats[0].cast == [{"id": "wren", "view": "closeup", "outfit": "default", "position": "left"}]
    assert beats[1].cast == [{"id": "axiom", "view": "back", "outfit": "coat", "position": ""}]
    assert "cast_unknown" in beats[1].flags
    assert project.extra["bible"]["wardrobe"]["s1"]["axiom"] == "coat"
    # cast survives a save/load round trip
    again = cast_runtime.montage.store.load("sb3")
    assert [b.cast for s in again.scenes for b in s.beats][0] == beats[0].cast


def test_beat_cast_cast_project_with_empty_beat_cast_matches_subject_names(cast_runtime):
    """A character added to a legacy project after the storyboard: the beat still names them."""
    project = _make_project(cast_runtime, "bc6", cast=["axiom", "wren"])
    beat = Beat(id="s1b1", text="x", subject=["WREN"])
    assert [e["id"] for e in beat_cast(project, beat, cast_runtime.consistency)] == ["wren"]
    both = Beat(id="s1b2", text="x", subject=["Axiom", "Wren"])
    assert [e["id"] for e in beat_cast(project, both, cast_runtime.consistency)] == ["axiom", "wren"]
    assert beat_cast(project, Beat(id="s1b3", text="x", subject=["Nobody"]), cast_runtime.consistency) == []
    by_line = Beat(id="s1b4", text="Then Wren ran.", subject=["crowd"])
    assert [e["id"] for e in beat_cast(project, by_line, cast_runtime.consistency)] == ["wren"]
