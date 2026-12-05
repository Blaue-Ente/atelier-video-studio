"""Project cast: several characters frozen per project, each as its own copy."""

from __future__ import annotations

import json

import pytest

from app.errors import ValidationFailed
from tests.conftest import TINY_PNG

PNG_URL = "data:image/png;base64," + __import__("base64").b64encode(TINY_PNG).decode()


def _character(rt, cid: str, description: str = "a pilot", *, images: int = 1, views: list | None = None):
    profile = {"views": views} if views else {}
    rt.consistency.save_character({"id": cid, "name": cid.title(), "description": description, "profile": profile})
    for _ in range(images):
        rt.consistency.add_image("character", cid, PNG_URL)


@pytest.fixture
def two_characters(montage_runtime):
    _character(montage_runtime, "axiom", "tall robot", images=2)
    _character(montage_runtime, "wren", "young courier", images=1)
    montage_runtime.montage.save_project({"name": "ep1"})
    return montage_runtime


def test_old_project_without_cast_loads(montage_runtime):
    folder = montage_runtime.montage.store.folder_for("old")
    folder.mkdir(parents=True)
    (folder / "project.json").write_text(json.dumps({"name": "old", "script": "x"}), encoding="utf-8")
    assert montage_runtime.montage.store.load("old").cast == []


def test_effective_cast_falls_back_to_hero(two_characters):
    montage = two_characters.montage
    project = montage.lock_hero("ep1", "axiom")
    assert project.cast == []
    assert montage.effective_cast(project) == ["axiom"]


def test_effective_cast_is_empty_without_cast_or_hero(two_characters):
    montage = two_characters.montage
    assert montage.effective_cast(montage.get_project("ep1")) == []


def test_set_cast_freezes_each_member(two_characters):
    montage = two_characters.montage
    project = montage.set_cast("ep1", ["axiom", "wren"])
    assert project.cast == ["axiom", "wren"]
    assert montage.effective_cast(project) == ["axiom", "wren"]
    assert (montage.store.cast_dir("ep1", "wren") / "meta.yaml").is_file()
    assert (montage.store.cast_dir("ep1", "axiom") / "meta.yaml").is_file()
    assert montage.get_project("ep1").cast == ["axiom", "wren"]


def test_set_cast_does_not_change_the_hero(two_characters):
    montage = two_characters.montage
    montage.lock_hero("ep1", "axiom")
    project = montage.set_cast("ep1", ["wren", "axiom"])
    assert project.character_id == "axiom"
    assert project.cast == ["wren", "axiom"]


def test_frozen_member_does_not_change_with_the_library(two_characters):
    rt = two_characters
    rt.montage.set_cast("ep1", ["axiom", "wren"])
    rt.consistency.save_character({"id": "wren", "name": "Wren", "description": "now an old sailor"})
    assert rt.consistency.get_character("wren").description == "now an old sailor"
    assert rt.consistency.resolve_character("wren", "ep1").description == "young courier"
    rt.consistency.delete_character("wren")
    assert rt.consistency.resolve_character("wren", "ep1").description == "young courier"


def test_resolve_prefers_cast_over_hero_and_library(two_characters):
    rt = two_characters
    rt.montage.lock_hero("ep1", "axiom")
    rt.montage.set_cast("ep1", ["axiom"])
    rt.consistency.save_character({"id": "axiom", "name": "Axiom", "description": "rebuilt"})
    assert rt.consistency.resolve_character("axiom", "ep1").description == "tall robot"
    # Without a project the live character is used, as before.
    assert rt.consistency.resolve_character("axiom").description == "rebuilt"


def test_resolve_keeps_the_hero_when_cast_is_empty(two_characters):
    rt = two_characters
    rt.montage.lock_hero("ep1", "axiom")
    rt.consistency.save_character({"id": "axiom", "name": "Axiom", "description": "rebuilt"})
    assert rt.consistency.resolve_character("axiom", "ep1").description == "tall robot"


def test_removing_a_member_unfreezes_it(two_characters):
    montage = two_characters.montage
    montage.set_cast("ep1", ["axiom", "wren"])
    project = montage.set_cast("ep1", ["axiom"])
    assert project.cast == ["axiom"]
    assert not montage.store.cast_dir("ep1", "wren").exists()
    assert montage.store.cast_dir("ep1", "axiom").exists()


def test_kept_member_is_not_refrozen(two_characters):
    rt = two_characters
    rt.montage.set_cast("ep1", ["wren"])
    rt.consistency.save_character({"id": "wren", "name": "Wren", "description": "changed"})
    rt.montage.set_cast("ep1", ["wren", "axiom"])
    assert rt.consistency.resolve_character("wren", "ep1").description == "young courier"


def test_unknown_id_is_rejected_and_nothing_changes(two_characters):
    montage = two_characters.montage
    montage.set_cast("ep1", ["axiom"])
    with pytest.raises(ValidationFailed) as info:
        montage.set_cast("ep1", ["wren", "ghost"])
    assert "Няма такъв герой: ghost" in str(info.value)
    assert montage.get_project("ep1").cast == ["axiom"]
    assert not montage.store.cast_dir("ep1", "wren").exists()


def test_duplicates_collapse_keeping_order(two_characters):
    project = two_characters.montage.set_cast("ep1", ["wren", "axiom", "wren"])
    assert project.cast == ["wren", "axiom"]


def test_cast_summary_lists_members_with_views(montage_runtime):
    rt = montage_runtime
    _character(rt, "axiom", images=2, views=[{"index": 1, "view": "side", "outfit": "default"}])
    rt.montage.save_project({"name": "ep1"})
    rt.montage.set_cast("ep1", ["axiom"])
    (item,) = rt.montage.store.cast_summary("ep1")
    assert item["id"] == "axiom" and item["name"] == "Axiom" and item["image_count"] == 2
    assert [v["view"] for v in item["views"]] == ["any", "side"]
    assert item["image_urls"] == [
        "/api/projects/ep1/cast/axiom/images/0",
        "/api/projects/ep1/cast/axiom/images/1",
    ]


def test_cast_dir_rejects_path_tricks(montage_runtime):
    with pytest.raises(ValidationFailed):
        montage_runtime.montage.store.cast_dir("ep1", "../hero")


def test_cast_api_preview_confirm_and_images(two_characters, montage_client):
    client = montage_client
    preview = client.put("/api/projects/ep1/cast", json={"cast": ["axiom", "wren"]}).json()
    assert preview["confirm_required"] is True
    assert [c["id"] for c in preview["cast"]] == ["axiom", "wren"]
    assert client.get("/api/projects/ep1/cast").json()["cast"] == []
    res = client.put("/api/projects/ep1/cast", json={"cast": ["axiom", "wren"], "confirm": True}).json()
    assert res["project"]["cast"] == ["axiom", "wren"]
    got = client.get("/api/projects/ep1/cast").json()
    assert [c["id"] for c in got["cast"]] == ["axiom", "wren"]
    assert client.get(got["cast"][0]["image_urls"][0]).status_code == 200
    assert client.get("/api/projects/ep1/cast/wren/images/9").status_code == 404
    assert client.put("/api/projects/ep1/cast", json={"cast": ["ghost"], "confirm": True}).status_code == 400


def test_export_passes_the_whole_series_cast(montage_runtime):
    from app.writers.export import _export
    from app.writers.models import SeriesSettings

    rt = montage_runtime
    _character(rt, "axiom")
    _character(rt, "wren")
    series = SeriesSettings(slug="s", title="S", cast=["ghost", "axiom", "wren"])
    _export(rt.montage, series, "s-e01", "## A\nAxiom and Wren talk.", overwrite=False)
    project = rt.montage.get_project("s-e01")
    assert project.cast == ["axiom", "wren"]
    assert project.character_id == "axiom"
    assert (rt.montage.store.cast_dir("s-e01", "wren") / "meta.yaml").is_file()


def test_cast_copy_of_the_locked_hero_comes_from_the_frozen_hero(two_characters):
    rt = two_characters
    rt.montage.lock_hero("ep1", "axiom")
    rt.consistency.save_character({"id": "axiom", "name": "Axiom", "description": "rebuilt"})
    rt.montage.set_cast("ep1", ["axiom", "wren"])
    assert rt.consistency.resolve_character("axiom", "ep1").description == "tall robot"
    meta = (rt.montage.store.cast_dir("ep1", "axiom") / "meta.yaml").read_text(encoding="utf-8")
    assert "rebuilt" not in meta
    # A member that is not the hero still comes from the live catalog.
    rt.consistency.save_character({"id": "wren", "name": "Wren", "description": "an old sailor"})
    rt.montage.store.unlock_cast_member("ep1", "wren")
    rt.montage.set_cast("ep1", ["axiom", "wren"])
    assert rt.consistency.resolve_character("wren", "ep1").description == "an old sailor"
