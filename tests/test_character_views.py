import base64

import pytest

from app.character_views import identity_text, outfit_text, view_entries, view_from_filename
from app.errors import ValidationFailed
from tests.conftest import TINY_PNG

PNG_URL = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode()


@pytest.fixture
def store_with_character(runtime):
    store = runtime.consistency
    store.save_character({"id": "axiom", "name": "AXIOM", "description": "grey robot"})
    store.add_image("character", "axiom", PNG_URL)
    store.add_image("character", "axiom", PNG_URL)
    return store


def test_untagged_images_are_any_default(store_with_character):
    entity = store_with_character.get_character("axiom")
    assert view_entries(entity) == [
        {"index": 0, "view": "any", "outfit": "default"},
        {"index": 1, "view": "any", "outfit": "default"},
    ]


def test_add_image_records_view_and_outfit(store_with_character):
    e = store_with_character.add_image("character", "axiom", PNG_URL, view="side", outfit="apron")
    assert view_entries(e)[-1] == {"index": 2, "view": "side", "outfit": "apron"}


def test_unknown_view_is_refused(store_with_character):
    with pytest.raises(ValidationFailed):
        store_with_character.add_image("character", "axiom", PNG_URL, view="profile")
    assert len(store_with_character.get_character("axiom").image_paths) == 2


def test_removing_an_image_shifts_later_views(store_with_character):
    store_with_character.tag_image("character", "axiom", 1, view="back", outfit="default")
    e = store_with_character.remove_image("character", "axiom", 0)
    assert view_entries(e) == [{"index": 0, "view": "back", "outfit": "default"}]
    assert all(v["index"] < len(e.image_paths) for v in e.profile["views"])


def test_tag_image_rejects_bad_index_and_view(store_with_character):
    with pytest.raises(ValidationFailed):
        store_with_character.tag_image("character", "axiom", 5, view="front", outfit="default")
    with pytest.raises(ValidationFailed):
        store_with_character.tag_image("character", "axiom", 0, view="profile", outfit="default")


def test_out_of_range_entries_are_ignored(store_with_character):
    entity = store_with_character.get_character("axiom")
    entity.profile["views"] = [{"index": 7, "view": "back", "outfit": "x"}, {"index": 0, "view": "front", "outfit": "a"}]
    assert view_entries(entity) == [
        {"index": 0, "view": "front", "outfit": "a"},
        {"index": 1, "view": "any", "outfit": "default"},
    ]


def test_identity_falls_back_to_description(store_with_character):
    assert identity_text(store_with_character.get_character("axiom")) == "grey robot"


def test_saving_profile_keeps_identity_and_outfits(store_with_character):
    store_with_character.save_character(
        {"id": "axiom", "name": "AXIOM", "profile": {"identity": "one amber lens", "outfits": {"apron": "checked apron"}}}
    )
    e = store_with_character.get_character("axiom")
    assert identity_text(e) == "one amber lens" and outfit_text(e, "apron") == "checked apron"


def test_resaving_without_profile_keys_keeps_them(store_with_character):
    store_with_character.tag_image("character", "axiom", 0, view="front", outfit="apron")
    store_with_character.save_character(
        {"id": "axiom", "name": "AXIOM", "profile": {"identity": "one amber lens", "outfits": {"apron": "x"}}}
    )
    store_with_character.save_character({"id": "axiom", "name": "AXIOM", "profile": {"singer": True}})
    e = store_with_character.get_character("axiom")
    assert identity_text(e) == "one amber lens" and outfit_text(e, "apron") == "x"
    assert view_entries(e)[0] == {"index": 0, "view": "front", "outfit": "apron"}


@pytest.mark.parametrize(
    "name,view",
    [
        ("01_front_a.png", "front"),
        ("02_three_quarter.png", "three_quarter"),
        ("03_side.png", "side"),
        ("04_back.png", "back"),
        ("05_head.png", "closeup"),
        ("06_mug.png", None),
        ("IMG_1034.jpg", None),
        ("photo_2340.png", None),
        ("background.png", None),
        ("inside.png", None),
        ("storefront.png", None),
        ("overhead.png", None),
        ("hero_three-quarter.png", "three_quarter"),
    ],
)
def test_view_from_filename(name, view):
    assert view_from_filename(name) == view


def test_add_after_remove_never_overwrites_a_survivor(runtime):
    store = runtime.consistency
    store.save_character({"id": "zed", "name": "Zed"})
    for n in range(3):
        png = TINY_PNG + bytes([n])
        store.add_image("character", "zed", "data:image/png;base64," + base64.b64encode(png).decode(),
                        view=("front", "side", "back")[n])
    store.remove_image("character", "zed", 0)
    e = store.add_image("character", "zed", "data:image/png;base64," + base64.b64encode(TINY_PNG + b"	").decode())
    assert len(set(e.image_paths)) == 3
    from pathlib import Path
    assert [Path(p).read_bytes()[-1] for p in e.image_paths] == [1, 2, 9]
    assert view_entries(e)[:2] == [
        {"index": 0, "view": "side", "outfit": "default"},
        {"index": 1, "view": "back", "outfit": "default"},
    ]
