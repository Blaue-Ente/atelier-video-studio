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
        (r"C:\x\front_a.png", "front"),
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


# ---------------------------------------------------------------- CLI import / views

def _cli(monkeypatch, runtime, argv):
    import app.cli as cli

    monkeypatch.setattr(cli, "build_runtime", lambda *a, **k: runtime)
    return cli.main(argv)


def test_character_import_maps_file_names(runtime, monkeypatch, tmp_path, capsys):
    runtime.consistency.save_character({"id": "axiom", "name": "AXIOM"})
    files = []
    for n in ("01_front_a.png", "04_back.png", "06_mug.png"):
        (tmp_path / n).write_bytes(TINY_PNG)
        files.append(str(tmp_path / n))
    assert _cli(monkeypatch, runtime, ["character", "import", "axiom", *files]) == 0
    out = capsys.readouterr().out
    assert "01_front_a.png → front/default" in out and "06_mug.png → any/default" in out
    views = [e["view"] for e in view_entries(runtime.consistency.get_character("axiom"))]
    assert views == ["front", "back", "any"]


def test_character_import_view_flag_wins(runtime, monkeypatch, tmp_path, capsys):
    runtime.consistency.save_character({"id": "axiom", "name": "AXIOM"})
    f = tmp_path / "01_front_a.png"
    f.write_bytes(TINY_PNG)
    assert _cli(monkeypatch, runtime, ["character", "import", "axiom", str(f), "--view", "side", "--outfit", "apron"]) == 0
    assert view_entries(runtime.consistency.get_character("axiom")) == [{"index": 0, "view": "side", "outfit": "apron"}]


def test_character_import_unknown_id_exits_2(runtime, monkeypatch, tmp_path, capsys):
    f = tmp_path / "a.png"
    f.write_bytes(TINY_PNG)
    assert _cli(monkeypatch, runtime, ["character", "import", "ghost", str(f)]) == 2
    assert "Няма такъв герой: ghost" in capsys.readouterr().err
    assert _cli(monkeypatch, runtime, ["character", "views", "ghost"]) == 2


def test_character_views_lists_tags(runtime, monkeypatch, capsys):
    runtime.consistency.save_character({"id": "axiom", "name": "AXIOM"})
    runtime.consistency.add_image("character", "axiom", PNG_URL, view="back", outfit="apron")
    assert _cli(monkeypatch, runtime, ["character", "views", "axiom"]) == 0
    assert "0  back/apron" in capsys.readouterr().out


# ---------------------------------------------------------------- tagging API

@pytest.fixture
def character_with_two_images(runtime):
    runtime.consistency.save_character({"id": "axiom", "name": "AXIOM"})
    runtime.consistency.add_image("character", "axiom", PNG_URL)
    runtime.consistency.add_image("character", "axiom", PNG_URL)


def test_tag_image_route(client, character_with_two_images):
    r = client.patch("/api/characters/axiom/images/1", json={"view": "back", "outfit": "default"})
    assert r.status_code == 200
    assert r.json()["character"]["profile"]["views"][-1]["view"] == "back"


def test_tag_image_route_refuses_unknown_view(client, character_with_two_images):
    r = client.patch("/api/characters/axiom/images/1", json={"view": "upside", "outfit": "default"})
    assert r.status_code == 400


def test_references_route_applies_view_and_outfit(client, runtime, character_with_two_images):
    asset = runtime.image_service.gallery.upload_data_url(PNG_URL, title="x", tags=["t"], kind="image")
    r = client.post("/api/characters/axiom/references", json={"asset_ids": [asset.id], "view": "side", "outfit": "coat"})
    assert r.status_code == 200
    assert r.json()["character"]["profile"]["views"][-1] == {"index": 2, "view": "side", "outfit": "coat"}
