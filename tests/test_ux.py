"""The five UI helpers: money meter, waiting-for-you list, resume, redo one shot, pick between two pictures."""

from __future__ import annotations

import pytest

from app.errors import ValidationFailed
from tests.test_musicvideo import OPTS, _service, song_dir  # noqa: F401  (fixture re-used)


async def _done_clip(runtime, monkeypatch, song_dir, **extra):  # noqa: F811
    service, rendered = _service(runtime, monkeypatch)
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS, **extra})
    done = await service.confirm(created["project"], wait=True)
    assert done["status"] == "done", done["error"]
    return service, done, rendered


async def test_key_stills_get_two_pictures_and_the_user_picks(runtime, monkeypatch, song_dir, fake_image_provider):  # noqa: F811
    service, done, rendered = await _done_clip(runtime, monkeypatch, song_dir)
    picks = [s for s in done["shots"] if s["pick"]]
    assert picks and picks[0]["id"] == "sh001"  # the opening shot is always a key still
    assert all(len(s["alternatives"]) == 2 for s in picks)
    extra = next(b for b in done["estimate"]["breakdown"] if b["item"] == "second pictures")
    assert extra["count"] == len(picks)
    shot = picks[0]
    other = next(a for a in shot["alternatives"] if a != shot["asset_id"])
    picked = await service.pick_picture(done["project"], shot["id"], other)
    assert picked["needs_render"] is True
    assert service.load(done["project"])["shots"][0]["asset_id"] == other
    with pytest.raises(ValidationFailed):
        await service.pick_picture(done["project"], shot["id"], "not-one-of-the-two")
    again = await service.rerender(done["project"], wait=True)
    final = service.load(done["project"])
    assert final["status"] == "done" and not final.get("needs_render")
    assert rendered["sources"]["sh001"][0].name.startswith(other) or other in str(rendered["sources"]["sh001"][0])
    assert again["project"] == done["project"]


async def test_two_pictures_can_be_switched_off(runtime, monkeypatch, song_dir):  # noqa: F811
    _service_obj, done, _ = await _done_clip(runtime, monkeypatch, song_dir, pick_two=False)
    assert not any(s["pick"] for s in done["shots"])
    assert not any(b["item"] == "second pictures" for b in done["estimate"]["breakdown"])


async def test_redo_one_shot_estimates_first_then_pays_only_that_shot(runtime, monkeypatch, song_dir,  # noqa: F811
                                                                     fake_image_provider):
    service, done, rendered = await _done_clip(runtime, monkeypatch, song_dir)
    target = next(s for s in done["shots"] if not s["pick"])
    before_calls = len(fake_image_provider.submitted)
    estimate = await service.redo_shot(done["project"], target["id"], note="по-отблизо, без тълпа")
    assert estimate["confirm_required"] and estimate["amount_usd"] == pytest.approx(0.02)
    assert len(fake_image_provider.submitted) == before_calls  # nothing spent yet
    await service.redo_shot(done["project"], target["id"], note="по-отблизо, без тълпа", confirm=True, wait=True)
    after = service.load(done["project"])
    assert after["status"] == "done", after.get("error")
    assert len(fake_image_provider.submitted) == before_calls + 1  # only that one picture
    assert fake_image_provider.submitted[-1].prompt.startswith("по-отблизо, без тълпа")
    redone = next(s for s in after["shots"] if s["id"] == target["id"])
    assert redone["asset_id"] and redone["asset_id"] != target["asset_id"]


async def test_overview_lists_money_waiting_items_and_resume(runtime, monkeypatch, song_dir, client):  # noqa: F811
    service, _ = _service(runtime, monkeypatch)
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS})
    runtime.settings.update({"daily_spend_cap_usd": 3.0})
    data = client.get("/api/overview").json()
    assert data["spend"]["daily_cap_usd"] == 3.0
    assert data["spend"]["pending_usd"] == pytest.approx(created["estimate"]["amount_usd"])
    waiting = data["inbox"][0]
    assert waiting["kind"] == "clip_confirm" and waiting["action"] == "Направи клипа"
    assert waiting["target"] == {"tab": "clip", "clip": created["project"]}
    assert data["resume"]["target"]["clip"] == created["project"]
    assert data["counts"]["clips"] == 1


def test_lipsync_spend_is_in_the_daily_total(runtime):
    runtime.musicvideo._record_spend(provider="fal", model="kling", cost=0.07, what="lip-sync test")
    from app.overview import spend

    money = spend(runtime)
    assert money["by_provider"]["fal"] == pytest.approx(0.07)
    assert runtime.db.daily_spend_usd() == pytest.approx(0.07)


async def test_deleting_a_clip_keeps_the_publish_folder_and_shared_videos(runtime, monkeypatch, song_dir, client):  # noqa: F811
    service, done, _ = await _done_clip(runtime, monkeypatch, song_dir)
    name = done["project"]
    video = done["outputs"]["video"]
    folder = service.root / name
    publish = runtime.publisher.root() / "kept"
    publish.mkdir(parents=True)
    data = service.load(name)
    data["outputs"]["publish_folder"] = str(publish)
    service.save(data)
    res = client.delete(f"/api/musicvideo/{name}")
    assert res.status_code == 200, res.text
    body = res.json()
    assert not folder.exists() and video in body["removed"]
    assert publish.is_dir() and body["kept_publish_folder"] == str(publish)
    assert client.get(f"/api/musicvideo/{name}").status_code == 404


def test_eta_comes_from_the_runs_own_pace():
    from app.musicvideo.service import eta_seconds

    data = {"status": "running", "run_started_at": 1000.0, "run_started_pct": 0, "pct": 25}
    assert eta_seconds(data, now=1100.0) == 300  # 25 % in 100 s -> 75 % in 300 s
    assert eta_seconds({**data, "pct": 2}, now=1100.0) is None  # too early to tell
    assert eta_seconds({**data, "status": "done"}, now=1100.0) is None


async def test_redo_can_replace_the_description_by_hand(runtime, monkeypatch, song_dir, fake_image_provider):  # noqa: F811
    service, done, _ = await _done_clip(runtime, monkeypatch, song_dir)
    target = next(s for s in done["shots"] if not s["pick"])
    mine = "a lone accordion on an empty wooden chair, morning light"
    await service.redo_shot(done["project"], target["id"], prompt=mine, confirm=True, wait=True)
    after = next(s for s in service.load(done["project"])["shots"] if s["id"] == target["id"])
    assert after["prompt"] == mine
    assert fake_image_provider.submitted[-1].prompt.startswith(mine)


def test_project_cannot_be_deleted_while_it_renders(runtime, client):
    runtime.montage.save_project({"name": "busy-one", "script": "# T\n\n## A\n\nHi."})
    runtime.montage.enqueue("busy-one", kind="render")
    assert client.delete("/api/projects/busy-one").status_code == 409
    assert runtime.montage.store.path_for("busy-one").is_file()


def test_local_models_are_let_go_soon_after_use():
    from app.llm import OLLAMA_KEEP_ALIVE

    assert OLLAMA_KEEP_ALIVE == "20s"
