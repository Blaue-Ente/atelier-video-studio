import base64

import pytest

from app.providers.comfyui import ComfyUIImageProvider
from tests.conftest import TINY_PNG

DATA_URL = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode()


@pytest.fixture(autouse=True)
def offline_comfyui(monkeypatch):
    async def none_installed(self):
        return {}

    monkeypatch.setattr(ComfyUIImageProvider, "_installed_files", none_installed)


def _character_with_photo(client, name="Pic"):
    cid = client.post("/api/characters", json={"name": name, "description": "hand-written"}).json()["character"]["id"]
    client.post(f"/api/characters/{cid}/images", json={"data_url": DATA_URL})
    return cid


def test_model_without_reference_support_still_estimates_and_explains(client):
    cid = _character_with_photo(client)
    res = client.post(
        "/api/images/estimate",
        json={"provider": "comfyui", "model": "realvisxl-lightning", "character_id": cid, "prompt": "a street"},
    )
    assert res.status_code == 200, res.text
    assert "не използва референтните снимки" in res.json()["reference_note"]


def test_deleted_character_does_not_break_autofill_estimate(client):
    client.post("/api/projects/ghost-proj/split", json={"script": "## Scene 1\nA quiet street at night."})
    project = client.get("/api/projects/ghost-proj").json()["project"]
    project.update({"character_id": "ghost-hero", "image_provider": "comfyui", "image_model": "flux2-klein-4b"})
    client.put("/api/projects/ghost-proj", json=project)
    res = client.post("/api/projects/ghost-proj/autofill/estimate", json={})
    assert res.status_code == 200, res.text


def test_ai_generation_never_overwrites_an_existing_character(client, monkeypatch):
    import app.server as server
    from app.characters.generator import CharacterProfile

    client.put("/api/settings", json={"ai_assist_enabled": True})
    client.post("/api/characters", json={"name": "Anna", "description": "hand-written desc"})

    async def same_name(prompt, *, model, llm):
        return CharacterProfile(name="Anna", description="AI desc")

    monkeypatch.setattr(server, "generate_profile", same_name)
    res = client.post("/api/characters/generate", json={"prompt": "x"})
    assert res.status_code == 200, res.text
    assert res.json()["character"]["id"] != "anna"
    original = next(c for c in client.get("/api/characters").json()["characters"] if c["id"] == "anna")
    assert original["description"] == "hand-written desc"


def test_assist_endpoints_follow_the_switch_and_a_valid_model(client, monkeypatch):
    import app.server as server

    async def fake_suggest(field, text, context, *, model, llm):
        return "ok"

    monkeypatch.setattr(server, "suggest", fake_suggest)
    body = {"field": "prompt", "text": "x", "context": {}}
    assert client.post("/api/assist/suggest", json=body).status_code == 400  # switch is off by default
    assert client.post("/api/characters/generate", json={"prompt": "x"}).status_code == 400

    client.put("/api/settings", json={"ai_assist_enabled": True, "assist_model": "qwen2.5:7b"})
    bad = client.post("/api/assist/suggest", json=body)
    assert bad.status_code == 400  # no "ollama:" prefix and not a vendor/model id: would silently go to the cloud

    client.put("/api/settings", json={"assist_model": "ollama:qwen2.5:7b"})
    assert client.post("/api/assist/suggest", json=body).json() == {"suggestion": "ok"}
