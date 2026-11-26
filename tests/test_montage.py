from __future__ import annotations

from pathlib import Path

import pytest

from app.cli import main
from app.errors import ValidationFailed
from tests.conftest import TINY_PNG

SCRIPT = """## Alley
Rain needles the brick. EJ Bailey waits under the awning.

## Dispatch
The radio clicks. A job uptown, cash only.
"""


def test_health_lists_ffmpeg_and_tts(client):
    health = client.get("/api/health").json()
    assert health["ok"] is True
    assert "ffmpeg_available" in health
    ids = {item["id"] for item in health["tts"]}
    assert "kokoro" in ids
    assert "vibevoice" in ids
    page = client.get("/")
    assert "Montage" in page.text
    assert 'data-tab="montage"' in page.text


def test_project_save_and_split(montage_client, montage_runtime):
    created = montage_client.post("/api/projects", json={"name": "ep-12", "script": SCRIPT})
    assert created.status_code == 200
    project = created.json()["project"]
    assert project["name"] == "ep-12"
    assert len(project["scenes"]) == 2
    listed = montage_client.get("/api/projects").json()["projects"]
    assert any(item["name"] == "ep-12" for item in listed)
    disk = montage_runtime.paths.projects_dir / "ep-12" / "project.json"
    assert disk.is_file()


def test_tts_not_installed_on_default_client(client, monkeypatch):
    monkeypatch.setattr("app.tts.kokoro_engine.KokoroEngine.installed", lambda self: False)
    monkeypatch.setattr("app.tts.piper_engine.PiperEngine.installed", lambda self: False)
    caps = client.get("/api/montage").json()
    kokoro = next(item for item in caps["tts"] if item["id"] == "kokoro")
    assert kokoro["installed"] is False
    assert kokoro["status"] == "not installed"
    defaults = caps["tts_defaults"]
    assert defaults["voice"] == "am_fenrir"
    assert defaults["speed"] == 1.0
    assert any(item["voice"] == "en_US-bryce-medium" for item in defaults["fallbacks"])
    assert any(item["voice"] == "en_US-ryan" for item in defaults["blocked"])
    page = client.get("/")
    assert "EJ Bailey" in page.text
    assert "Jonas" not in page.text
    assert "## Alley" in page.text
    assert "am_fenrir" in client.get("/static/app.js").text
    js = client.get("/static/app.js").text
    assert "ensureMontageScript" in js
    # No silent sample: it once wrote into "night-shift-12" whenever Montage had no project open.
    assert "SAMPLE_SCRIPT" not in js and "night-shift-12" not in js
    assert "Първо отвори проект" in js


@pytest.mark.asyncio
async def test_narrate_and_render_jobs(montage_runtime):
    montage_runtime.montage.split_into_project("ep-12", SCRIPT)
    narrate = montage_runtime.montage.enqueue("ep-12", kind="narrate")
    finished = await montage_runtime.worker.wait_for(narrate.id, timeout=5)
    assert finished.status == "completed"
    extra = __import__("json").loads(finished.extra_json)
    assert extra["result"]["srt_path"]
    assert Path(extra["result"]["narration_path"]).is_file()
    gallery_audio = montage_runtime.gallery.list(kind="audio")
    assert gallery_audio

    render = montage_runtime.montage.enqueue("ep-12", kind="render", extra={"preview": True})
    done = await montage_runtime.worker.wait_for(render.id, timeout=5)
    assert done.status == "completed"
    assert done.output_path
    assert Path(done.output_path).read_bytes() == b"fake-mp4-bytes"
    assert extra.get("progress", 0) <= 100
    videos = montage_runtime.gallery.list(kind="video")
    assert any(asset.job_id == done.id for asset in videos)


def test_autofill_requires_confirm(montage_client, montage_runtime):
    montage_runtime.montage.split_into_project("empty-shots", SCRIPT)
    project = montage_runtime.montage.get_project("empty-shots")
    project.image_provider = "fake-image"
    project.image_model = "fake/image"
    montage_runtime.montage.store.save(project)

    estimate = montage_client.post("/api/projects/empty-shots/autofill/estimate", json={"animate": False})
    assert estimate.status_code == 200
    body = estimate.json()
    assert body["confirm_required"] is True
    assert body["needed"] == 2
    assert body["estimate"]["known"] is True
    assert body["estimate"]["amount_usd"] == pytest.approx(0.04)

    blocked = montage_client.post("/api/projects/empty-shots/autofill", json={"confirm": False})
    assert blocked.status_code == 400
    assert "confirm" in blocked.json()["error"]["message"].lower()

    filled = montage_client.post("/api/projects/empty-shots/autofill", json={"confirm": True})
    assert filled.status_code == 200
    scenes = filled.json()["project"]["scenes"]
    assert all(scene["asset_ids"] for scene in scenes)


@pytest.mark.asyncio
async def test_polish_on_click_only(montage_runtime):
    montage_runtime.montage.split_into_project("polish-me", SCRIPT)
    suggestions = await montage_runtime.montage.polish_suggest("polish-me", model="openrouter/fake-text")
    assert suggestions["title"].startswith("Night Shift")
    assert len(suggestions["scenes"]) == 2
    project = montage_runtime.montage.get_project("polish-me")
    assert project.scenes[0].title == "Alley"
    applied = montage_runtime.montage.apply_polish("polish-me")
    assert applied.scenes[0].title == "Alley"
    assert applied.scenes[0].shot_prompt.startswith("wet neon")
    assert applied.extra["youtube_title"].startswith("Night Shift")


def test_cli_narrate_and_render(monkeypatch, montage_runtime, tmp_path, capsys):
    monkeypatch.setattr("app.cli.build_runtime", lambda: montage_runtime)
    script = tmp_path / "episode.md"
    script.write_text(SCRIPT, encoding="utf-8")
    assert main(["narrate", "--text-file", str(script), "--engine", "kokoro", "--voice", "am_fenrir", "--project", "cli-ep"]) == 0
    narrate_out = capsys.readouterr().out
    assert "completed" in narrate_out or "id        " in narrate_out
    assert "engine    kokoro" in narrate_out
    assert main(["render", "--project", "cli-ep", "--preview"]) == 0
    render_out = capsys.readouterr().out
    assert "model     kokoro" not in render_out
    assert "encoder   ffmpeg" in render_out
    project = montage_runtime.montage.get_project("cli-ep")
    assert project.narration_path
    assert Path(project.narration_path).is_file()


def test_cli_help_lists_montage(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "narrate" in out
    assert "render" in out


def test_split_api(montage_client):
    res = montage_client.post("/api/script/split", json={"text": SCRIPT})
    assert res.status_code == 200
    assert len(res.json()["scenes"]) == 2


def test_save_with_empty_scene_list_splits_script(montage_client):
    created = montage_client.post(
        "/api/projects",
        json={"name": "from-ui", "script": SCRIPT, "scenes": []},
    )
    assert created.status_code == 200
    scenes = created.json()["project"]["scenes"]
    assert len(scenes) == 2
    assert scenes[0]["id"] == "s01"
    assert scenes[0]["title"] == "Alley"

    again = montage_client.post(
        "/api/projects",
        json={"name": "from-ui", "script": SCRIPT, "scenes": []},
    )
    assert len(again.json()["project"]["scenes"]) == 2


def test_split_empty_script_returns_error(montage_client):
    montage_client.post("/api/projects", json={"name": "blank-ep", "script": ""})
    res = montage_client.post("/api/projects/blank-ep/split", json={"script": ""})
    assert res.status_code == 400
    assert "no scenes" in res.json()["error"]["message"].lower()


def test_split_sample_markdown_starts_at_s01(montage_client):
    sample = (Path(__file__).resolve().parents[1] / "config/samples/ej-bailey-night-shift.md").read_text(
        encoding="utf-8"
    )
    res = montage_client.post("/api/script/split", json={"text": sample})
    assert res.status_code == 200
    scenes = res.json()["scenes"]
    assert scenes[0]["id"] == "s01"
    assert scenes[0]["title"] == "Alley"
    split = montage_client.post("/api/projects/night-shift-demo/split", json={"script": sample})
    assert split.status_code == 200
    project = split.json()["project"]
    assert [s["id"] for s in project["scenes"]] == ["s01", "s02"]


def test_still_without_asset_renders_title_card(montage_runtime, fake_ffmpeg):
    montage_runtime.montage.split_into_project("cards", SCRIPT)
    montage_runtime.montage.narrate("cards")
    result = montage_runtime.montage.render("cards", preview=True)
    blob = " ".join(" ".join(cmd) for cmd in result["plan"]["commands"])
    assert "lavfi" in blob or "title-card" in blob


def test_ingest_png_into_scene(montage_runtime):
    still = montage_runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="ref")
    project = montage_runtime.montage.split_into_project("with-still", SCRIPT)
    project.scenes[0].asset_ids = [still.id]
    montage_runtime.montage.store.save(project)
    loaded = montage_runtime.montage.get_project("with-still")
    assert loaded.scenes[0].asset_ids == [still.id]
