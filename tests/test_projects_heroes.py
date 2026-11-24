"""Style presets, heroes with a fixed style, project folders and hero confirmation."""

from __future__ import annotations

import json

import pytest

from app.characters.generator import generate_portraits
from app.schemas import ConsistencyEntity
from tests.conftest import TINY_PNG

PNG_URL = "data:image/png;base64," + __import__("base64").b64encode(TINY_PNG).decode()


def test_style_presets_are_available(client):
    styles = {s["id"]: s for s in client.get("/api/styles").json()["styles"]}
    for preset in ("pixar-3d", "anime-ghibli", "claymation", "cinematic-real", "comic-manga"):
        assert preset in styles
        assert styles[preset]["profile"].get("preset") is True
        assert styles[preset]["description"]


def test_deleted_preset_is_not_recreated(runtime, client):
    client.delete("/api/styles/claymation")
    runtime.consistency.ensure_presets()
    assert "claymation" not in {s.id for s in runtime.consistency.list_styles()}


def test_generated_hero_keeps_the_chosen_style(client, monkeypatch):
    import app.server as server
    from app.characters.generator import CharacterProfile

    async def fake_profile(prompt, *, model, llm):
        return CharacterProfile(name="Pip", description="a small fox mechanic")

    monkeypatch.setattr(server, "generate_profile", fake_profile)
    client.put("/api/settings", json={"ai_assist_enabled": True})
    res = client.post("/api/characters/generate", json={"prompt": "fox", "style_id": "pixar-3d"})
    assert res.status_code == 200
    assert res.json()["character"]["profile"]["style_id"] == "pixar-3d"


def test_generate_rejects_unknown_style(client, monkeypatch):
    client.put("/api/settings", json={"ai_assist_enabled": True})
    res = client.post("/api/characters/generate", json={"prompt": "fox", "style_id": "no-such-style"})
    assert res.status_code == 404


class _Recorder:
    def __init__(self, entity):
        self.consistency = type("C", (), {"get_character": lambda self, _id: entity})()
        self.payloads = []

    async def generate(self, payload):
        self.payloads.append(payload)
        return {"assets": []}


@pytest.mark.asyncio
async def test_portraits_use_the_hero_style():
    entity = ConsistencyEntity(id="pip", name="Pip", profile={"look": "red fur", "style_id": "pixar-3d"})
    images = _Recorder(entity)
    await generate_portraits("pip", count=1, confirm=True, images=images)
    assert images.payloads[0]["style_id"] == "pixar-3d"
    assert "red fur" in images.payloads[0]["prompt"]


@pytest.mark.asyncio
async def test_hero_style_applies_when_no_style_is_chosen(runtime):
    runtime.consistency.save_character({"id": "pip", "name": "Pip", "description": "fox", "profile": {"style_id": "claymation"}})
    request, _model, _est = await runtime.image_service.prepare(
        {"provider": "fake-image", "model": "fake/image", "prompt": "in a garage", "character_id": "pip"}
    )
    assert request.style_id == "claymation"
    assert "[Style:" in request.prompt


def test_project_lives_in_its_own_folder(client, runtime):
    client.post("/api/projects", json={"name": "fox-shorts", "script": "## A\nPip fixes a car."})
    folder = runtime.paths.projects_dir / "fox-shorts"
    assert (folder / "project.json").is_file()
    assert not (runtime.paths.projects_dir / "fox-shorts.json").exists()


def test_legacy_project_file_is_migrated(client, runtime):
    legacy = runtime.paths.projects_dir / "old-ep.json"
    legacy.write_text(json.dumps({"name": "old-ep", "script": "x", "scenes": []}), encoding="utf-8")
    names = [p["name"] for p in client.get("/api/projects").json()["projects"]]
    assert "old-ep" in names
    assert (runtime.paths.projects_dir / "old-ep" / "project.json").is_file()
    assert not legacy.exists()


def test_new_project_takes_default_image_model(client, runtime):
    runtime.settings.update({"default_image_provider": "comfyui", "default_image_model": "flux2-klein-4b"})
    project = client.post("/api/projects", json={"name": "defaults-ep"}).json()["project"]
    assert project["image_provider"] == "comfyui"
    assert project["image_model"] == "flux2-klein-4b"


def test_delete_project_removes_folder(client, runtime):
    client.post("/api/projects", json={"name": "gone-ep"})
    assert client.delete("/api/projects/gone-ep").status_code == 200
    assert not (runtime.paths.projects_dir / "gone-ep").exists()


def _hero(runtime):
    runtime.consistency.save_character(
        {"id": "pip", "name": "Pip", "description": "a small fox mechanic", "profile": {"style_id": "pixar-3d"}, "images": [PNG_URL]}
    )


def test_hero_needs_confirmation_then_is_locked_into_project(client, runtime):
    _hero(runtime)
    client.post("/api/projects", json={"name": "fox-shorts"})
    preview = client.post("/api/projects/fox-shorts/hero", json={"character_id": "pip"}).json()
    assert preview["confirm_required"] is True
    assert preview["hero"]["name"] == "Pip" and preview["hero"]["image_count"] == 1
    assert client.get("/api/projects/fox-shorts").json()["project"]["character_id"] is None

    done = client.post("/api/projects/fox-shorts/hero", json={"character_id": "pip", "confirm": True}).json()
    assert done["project"]["character_id"] == "pip"
    assert done["project"]["style_id"] == "pixar-3d"
    assert (runtime.paths.projects_dir / "fox-shorts" / "hero" / "meta.yaml").is_file()
    body = client.get("/api/projects/fox-shorts").json()
    assert body["hero"]["name"] == "Pip"
    assert body["missing_characters"] == []


@pytest.mark.asyncio
async def test_locked_hero_survives_catalog_changes(client, runtime):
    _hero(runtime)
    client.post("/api/projects", json={"name": "fox-shorts"})
    client.post("/api/projects/fox-shorts/hero", json={"character_id": "pip", "confirm": True})
    runtime.consistency.delete_character("pip")
    request, _m, _e = await runtime.image_service.prepare(
        {"provider": "fake-image", "model": "fake/image", "prompt": "garage", "character_id": "pip", "project": "fox-shorts"}
    )
    assert "a small fox mechanic" in request.prompt
    assert len(request.input_images) == 1
    assert client.get("/api/projects/fox-shorts").json()["missing_characters"] == []


def test_unlock_hero(client, runtime):
    _hero(runtime)
    client.post("/api/projects", json={"name": "fox-shorts"})
    client.post("/api/projects/fox-shorts/hero", json={"character_id": "pip", "confirm": True})
    res = client.delete("/api/projects/fox-shorts/hero")
    assert res.json()["project"]["character_id"] is None
    assert not (runtime.paths.projects_dir / "fox-shorts" / "hero").exists()


def test_project_images_are_tagged(client, runtime):
    client.post("/api/projects", json={"name": "fox-shorts"})
    res = client.post(
        "/api/images",
        json={"provider": "fake-image", "model": "fake/image", "prompt": "a car", "project": "fox-shorts"},
    )
    assert res.status_code == 200, res.text
    assets = client.get("/api/assets", params={"tag": "project:fox-shorts"}).json()["assets"]
    assert assets


def test_project_path_is_validated(client):
    res = client.post(
        "/api/images",
        json={"provider": "fake-image", "model": "fake/image", "prompt": "x", "project": "../../etc"},
    )
    # The slug is sanitised, so a path never escapes data/projects/.
    assert res.status_code == 200
    assert "project:etc" in res.json()["assets"][0]["tags"]


def test_cyrillic_names_get_readable_ids(runtime):
    assert runtime.consistency.unique_character_id("Филя") == "filya"
    assert runtime.consistency.unique_character_id("Щастлив Жоро") == "shtastliv-zhoro"


def test_profile_prompt_asks_for_english_appearance():
    from app.characters.generator import PROFILE_SYSTEM

    assert "английски" in PROFILE_SYSTEM
    for key in ("look", "outfit", "distinct_marks", "description"):
        assert key in PROFILE_SYSTEM


@pytest.mark.asyncio
async def test_user_idea_is_sent_as_a_hard_requirement():
    from app.characters.generator import CharacterProfile, generate_profile

    seen = {}

    class _LLM:
        async def complete(self, *, model, system, user, schema, retries):
            seen["user"] = user
            return CharacterProfile(name="Филя", description="a fox"), "ok"

    await generate_profile("млад механик-лисица", model="ollama:x", llm=_LLM())
    assert "млад механик-лисица" in seen["user"]
    assert "задължително" in seen["user"].lower()
