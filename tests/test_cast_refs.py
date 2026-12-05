import base64

import pytest

from app.cast_refs import build_cast_references, effective_limit, pick_view_image
from app.schemas import ConsistencyEntity, ImageModel
from tests.conftest import TINY_PNG

PNG_URL = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode()
LOC = "data:image/png;base64,LOCATION"


def _entity(tmp_path, cid, name, tags, *, identity="", outfits=None, seed=None):
    """tags: one (view, outfit) per image; None entries are untagged."""
    paths = []
    for i in range(len(tags)):
        path = tmp_path / f"{cid}{i}.png"
        path.write_bytes(TINY_PNG)
        paths.append(str(path))
    views = [{"index": i, "view": t[0], "outfit": t[1]} for i, t in enumerate(tags) if t]
    profile = {}
    if views:
        profile["views"] = views
    if identity:
        profile["identity"] = identity
    if outfits:
        profile["outfits"] = outfits
    return ConsistencyEntity(id=cid, name=name, image_paths=paths, profile=profile, seed=seed)


def test_exact_view_and_outfit_wins(tmp_path):
    e = _entity(tmp_path, "axiom", "AXIOM", [("front", "default"), ("side", "apron"), ("side", "default")])
    assert pick_view_image(e, "side", "apron") == 1


def test_falls_back_to_three_quarter_then_front(tmp_path):
    e = _entity(tmp_path, "axiom", "AXIOM", [("front", "default"), ("three_quarter", "default")])
    assert pick_view_image(e, "back", "default") == 1
    f = _entity(tmp_path, "wren", "WREN", [("side", "default"), ("front", "default")])
    assert pick_view_image(f, "back", "default") == 1


def test_falls_back_to_any_outfit_image_then_anything(tmp_path):
    e = _entity(tmp_path, "axiom", "AXIOM", [("front", "default"), ("side", "apron")])
    assert pick_view_image(e, "back", "apron") == 1
    assert pick_view_image(e, "back", "unknown-outfit") == 0


def test_legacy_character_returns_first_image(tmp_path):
    e = _entity(tmp_path, "old", "Old", [None, None])
    assert pick_view_image(e, "closeup", "default") == 0


def test_no_images_returns_none(tmp_path):
    assert pick_view_image(_entity(tmp_path, "ghost", "Ghost", []), "front", "default") is None


@pytest.fixture
def chars(tmp_path):
    return {
        "axiom": _entity(tmp_path, "axiom", "AXIOM", [("front", "default"), ("side", "apron")],
                         identity="grey robot", outfits={"default": "a dented chassis"}),
        "wren": _entity(tmp_path, "wren", "WREN", [("front", "default")], identity="small courier"),
        "bolt": _entity(tmp_path, "bolt", "Bolt", [("front", "default")], identity="stray dog"),
    }


def _entry(cid, position="", view="front", outfit="default"):
    return {"id": cid, "view": view, "outfit": outfit, "position": position}


def test_two_characters_and_location_within_limit_4(chars):
    refs = build_cast_references([_entry("axiom", "left"), _entry("wren", "right")], chars, location_image=LOC, limit=4)
    assert len(refs.images) == 3 and not refs.trimmed
    assert refs.prompt.startswith("AXIOM from image 1")
    assert "(grey robot; wearing a dented chassis) on the left of the frame." in refs.prompt
    assert "WREN from image 2 (small courier) on the right of the frame." in refs.prompt
    assert "Background and light as in image 3" in refs.prompt
    assert refs.images[2] == LOC


def test_location_is_dropped_first_at_limit_2(chars):
    refs = build_cast_references([_entry("axiom"), _entry("wren")], chars, location_image=LOC, limit=2)
    assert len(refs.images) == 2 and "image 3" not in refs.prompt and "Background" not in refs.prompt
    assert refs.trimmed and refs.text_only == []


def test_third_character_is_text_only_at_limit_2(chars):
    refs = build_cast_references(
        [_entry("axiom"), _entry("wren"), _entry("bolt", "background")], chars, location_image=LOC, limit=2
    )
    assert len(refs.images) == 2 and refs.text_only == ["bolt"] and refs.trimmed
    assert "image 3" not in refs.prompt
    assert "Bolt (stray dog) in the background." in refs.prompt


def test_repeated_id_keeps_only_the_first_entry(chars):
    refs = build_cast_references(
        [_entry("axiom", "left", view="front"), _entry("wren"), _entry("axiom", "right", view="side")],
        chars, location_image=None, limit=4,
    )
    assert len(refs.images) == 2 and not refs.trimmed
    assert refs.prompt.count("AXIOM") == 1 and "on the right of the frame" not in refs.prompt


def test_one_image_per_character_even_with_many_views(chars):
    refs = build_cast_references([_entry("axiom")], chars, location_image=None, limit=4)
    assert len(refs.images) == 1 and not refs.trimmed


def test_character_without_images_is_text_only_but_not_trimmed(tmp_path):
    ghost = _entity(tmp_path, "ghost", "Ghost", [], identity="pale figure")
    refs = build_cast_references([_entry("ghost")], {"ghost": ghost}, location_image=None, limit=4)
    assert refs.images == [] and refs.text_only == ["ghost"] and not refs.trimmed
    assert refs.prompt == "Ghost (pale figure)."


def test_zero_limit_makes_everyone_text_only(chars):
    refs = build_cast_references([_entry("axiom"), _entry("wren")], chars, location_image=LOC, limit=0)
    assert refs.images == [] and refs.text_only == ["axiom", "wren"] and refs.trimmed


def test_effective_limit():
    base = {"id": "m", "name": "M", "provider": "p"}
    assert effective_limit(ImageModel.from_dict(base)) == 4
    assert effective_limit(ImageModel.from_dict({**base, "max_input_images": 2})) == 2
    assert effective_limit(ImageModel.from_dict({**base, "input_images": False, "max_input_images": 2})) == 0
    assert ImageModel.from_dict({**base, "max_input_images": 3}).max_input_images == 3
