from __future__ import annotations

import pytest

from app.errors import SpendCapExceeded


def test_ui_index_and_static(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "Atelier" in page.text
    assert "/static/app.js" in page.text
    assert "/static/styles.css" in page.text
    js = client.get("/static/app.js")
    assert js.status_code == 200
    assert 'masked[id] or ' not in js.text
    assert "masked[id] ||" in js.text
    assert "Generate" in page.text
    assert "Images" in page.text
    assert "Gallery" in page.text
    assert "Montage" in page.text
    assert "Герои и стилове" in page.text
    assert "Проекти" in page.text
    css = client.get("/static/styles.css")
    assert css.status_code == 200
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["ok"] is True
    assert "ffmpeg_available" in health.json()
    assert any(item["id"] == "kokoro" for item in health.json()["tts"])


def test_models_and_estimate_and_job_flow(client, runtime, fake_provider):
    models = client.get("/api/models?provider=fake")
    assert models.status_code == 200
    ids = [m["id"] for m in models.json()["models"]]
    assert "fake/demo" in ids

    estimate = client.post(
        "/api/estimate",
        json={"provider": "fake", "model": "fake/demo", "prompt": "rain on glass", "duration": 5, "resolution": "720p"},
    )
    assert estimate.status_code == 200
    body = estimate.json()["estimate"]
    assert body["known"] is True
    assert body["amount_usd"] == 0.5

    created = client.post(
        "/api/jobs",
        json={"provider": "fake", "model": "fake/demo", "prompt": "rain on glass", "duration": 5, "resolution": "720p"},
    )
    assert created.status_code == 200
    job = created.json()["job"]
    assert job["status"] in {"queued", "pending"}
    assert job["id"]
    listed = client.get("/api/jobs")
    assert any(item["id"] == job["id"] for item in listed.json()["jobs"])


@pytest.mark.asyncio
async def test_worker_completes_and_saves_file(runtime, fake_provider):
    job = await runtime.service.submit(
        {"provider": "fake", "model": "fake/demo", "prompt": "a lantern in fog", "duration": 4, "resolution": "720p"}
    )
    finished = await runtime.worker.wait_for(job.id, timeout=5)
    assert finished.status == "completed"
    assert finished.actual_cost == 0.4
    assert finished.output_path
    from pathlib import Path

    assert Path(finished.output_path).read_bytes() == b"fake-mp4-bytes"
    gallery = runtime.gallery.list(kind="video")
    assert gallery
    assert gallery[0].job_id == finished.id


@pytest.mark.asyncio
async def test_cancel_and_retry(runtime, fake_provider):
    job = await runtime.service.submit(
        {"provider": "fake", "model": "fake/demo", "prompt": "retry me", "duration": 4, "resolution": "720p"}
    )
    cancelled = await runtime.service.cancel(job.id)
    assert cancelled.status == "cancelled"
    assert fake_provider.cancelled == ["remote-1"]
    fake_provider.polls = 0
    retried = await runtime.service.retry(job.id)
    assert retried.parent_job_id == job.id
    assert retried.id != job.id


def test_settings_masks_keys(client):
    saved = client.put("/api/settings/keys", json={"provider": "openrouter", "api_key": "sk-or-v1-SUPERSECRETKEY9999"})
    assert saved.status_code == 200
    assert "SUPERSECRET" not in saved.text
    settings = client.get("/api/settings")
    assert settings.status_code == 200
    payload = settings.json()
    assert "SUPERSECRETKEY9999" not in settings.text
    assert payload["keys"]["openrouter"].startswith("sk-o")
    assert "SUPERSECRETKEY9999" not in payload["keys"]["openrouter"]


def test_validation_error_lists_supported(client):
    res = client.post(
        "/api/jobs",
        json={"provider": "fake", "model": "fake/demo", "prompt": "x", "duration": 99, "resolution": "720p"},
    )
    assert res.status_code == 400
    body = res.json()["error"]
    assert body["code"] == "validation_error"
    assert 4 in body["supported"]["durations"]


@pytest.mark.asyncio
async def test_spend_cap_blocks(runtime):
    runtime.settings.update({"per_job_spend_cap_usd": 0.01, "block_unknown_cost_when_capped": True})
    with pytest.raises(SpendCapExceeded):
        await runtime.service.submit(
            {"provider": "fake", "model": "fake/demo", "prompt": "x", "duration": 8, "resolution": "1080p"}
        )


def test_manual_model_roundtrip(client):
    res = client.post(
        "/api/models/manual",
        json={
            "provider": "fake",
            "id": "fake/custom",
            "name": "Custom",
            "supported_durations": [3],
            "supported_resolutions": ["720p"],
            "supported_aspect_ratios": ["16:9", "9:16"],
        },
    )
    assert res.status_code == 200
    models = client.get("/api/models?provider=fake").json()["models"]
    assert any(m["id"] == "fake/custom" for m in models)


def test_assist_suggest_endpoint(client, monkeypatch):
    import app.server as server

    async def fake_suggest(field, text, context, *, model, llm):
        assert field == "prompt"
        return "a rainy window at dusk"

    monkeypatch.setattr(server, "suggest", fake_suggest)
    client.put("/api/settings", json={"ai_assist_enabled": True})
    res = client.post("/api/assist/suggest", json={"field": "prompt", "text": "window", "context": {}})
    assert res.status_code == 200
    assert res.json() == {"suggestion": "a rainy window at dusk"}


def test_assist_settings_round_trip(client):
    res = client.put("/api/settings", json={"ai_assist_enabled": True, "assist_model": "ollama:qwen2.5:7b"})
    assert res.status_code == 200
    settings = client.get("/api/settings").json()["settings"]
    assert settings["ai_assist_enabled"] is True
    assert settings["assist_model"] == "ollama:qwen2.5:7b"


def test_character_generate_saves_draft_profile(client, monkeypatch):
    import app.server as server
    from app.characters.generator import CharacterProfile

    async def fake_profile(prompt, *, model, llm):
        return CharacterProfile(name="Mira Kol", description="a night-shift nurse with a grey coat")

    monkeypatch.setattr(server, "generate_profile", fake_profile)
    client.put("/api/settings", json={"ai_assist_enabled": True})
    res = client.post("/api/characters/generate", json={"prompt": "nurse"})
    assert res.status_code == 200
    character = res.json()["character"]
    assert character["name"] == "Mira Kol"
    assert character["profile"]["description"] == "a night-shift nurse with a grey coat"
    listed = client.get("/api/characters").json()["characters"]
    assert any(c["id"] == character["id"] for c in listed)


def test_portraits_need_confirmation(client, monkeypatch):
    import app.server as server
    from app.characters.generator import CharacterProfile

    async def fake_profile(prompt, *, model, llm):
        return CharacterProfile(name="Ada Lane", description="a stage magician")

    monkeypatch.setattr(server, "generate_profile", fake_profile)
    client.put("/api/settings", json={"ai_assist_enabled": True})
    character = client.post("/api/characters/generate", json={"prompt": "magician"}).json()["character"]
    res = client.post(f"/api/characters/{character['id']}/portraits", json={"count": 2, "confirm": False})
    assert res.status_code == 200
    body = res.json()
    assert body["confirm_required"] is True
    assert body["character"]["image_count"] == 0


def test_project_reports_missing_character(client):
    client.post("/api/projects/missing-hero-test/split", json={"script": "## Scene 1\nA quiet street at night."})
    project = client.get("/api/projects/missing-hero-test").json()["project"]
    project["character_id"] = "ghost-hero"
    client.put("/api/projects/missing-hero-test", json=project)
    body = client.get("/api/projects/missing-hero-test").json()
    assert body["missing_characters"] == ["ghost-hero"]


def test_publish_folder_is_a_setting(client, tmp_path):
    target = tmp_path / "Публикуване"
    res = client.put("/api/settings", json={"publish_dir": str(target)})
    assert res.status_code == 200
    assert client.get("/api/settings").json()["settings"]["publish_dir"] == str(target)
    assert client.put("/api/settings", json={"publish_dir": "relative/folder"}).status_code == 400
    assert client.put("/api/settings", json={"publish_dir": ""}).json()["settings"]["publish_dir"] == ""
