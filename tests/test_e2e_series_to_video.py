"""The whole road a person walks: idea -> bible -> outline -> pilot -> episodes -> Montage -> video -> publish folder.

Fake writer, voice, pictures and ffmpeg; nothing is spent and the real data folder is never touched.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.test_writers import FakeWriterLLM


@pytest.fixture
def studio(montage_client, montage_runtime, tmp_path):
    montage_runtime.montage.llm.chat_fn = FakeWriterLLM()
    montage_runtime.settings.update({"publish_dir": str(tmp_path / "Videos" / "Atelier")})
    return montage_client, montage_runtime


def _wait_series(api, slug, timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = api.get(f"/api/series/{slug}").json()
        if data["series"]["progress"]["state"] != "running":
            return data
        time.sleep(0.05)
    raise AssertionError("writing did not finish")


def _run_local_job(rt, job_id):
    job = rt.db.get_job(job_id)
    return rt.montage.process_job(job)


def test_idea_to_published_episode(studio):
    api, rt = studio
    log = []

    # 1. Idea -> series
    res = api.post("/api/series", json={"title": "Нощна смяна", "idea": "охранител в празен мол чува стъпки",
                                        "mode": "serial", "format_id": "micro-series", "episode_count": 3,
                                        "episode_minutes": 1})
    assert res.status_code == 200, res.text
    slug = res.json()["series"]["slug"]
    log.append(f"series {slug}")

    # 2. Bible, outline, pilot, episodes in one go
    assert api.post(f"/api/series/{slug}/generate", json={"stage": "all"}).status_code == 200
    data = _wait_series(api, slug)
    assert data["series"]["progress"]["state"] in {"done", "idle"}, data["series"]["progress"]
    assert data["bible"] and data["outline"] and data["pilot"]["script"]
    assert all(e["written"] for e in data["episodes"]) and len(data["episodes"]) == 3

    # 3. Pilot approved
    review = api.post(f"/api/series/{slug}/pilot/review", json={"approved": True, "notes": ""})
    assert review.json()["series"]["pilot"]["status"] == "approved"

    # 4. Episode 1 -> Montage project
    export = api.post(f"/api/series/{slug}/export", json={"target": "episode", "number": 1})
    assert export.status_code == 200, export.text
    name = export.json()["project"]
    assert name == f"{slug}-e01"
    opened = api.get(f"/api/projects/{name}").json()["project"]
    assert opened["scenes"], "the episode arrived without scenes"
    projects_before = {p["name"] for p in api.get("/api/projects").json()["projects"]}

    # 5. Montage: voice -> storyboard -> stills -> render
    job = api.post(f"/api/projects/{name}/narrate", json={}).json()
    job_id = (job.get("job") or job).get("id")
    done = _run_local_job(rt, job_id)
    assert done.status == "completed", done.error_message
    board = api.post(f"/api/montage/{name}/storyboard", json={})
    assert board.status_code == 200, board.text
    project = rt.montage.store.load(name)
    rt.montage.save_project({**project.to_dict(), "image_provider": "fake-image", "image_model": "fake/image"})
    est = api.post(f"/api/montage/{name}/frames/estimate", json={}).json()
    assert est["needed"] > 0
    frames = api.post(f"/api/montage/{name}/frames", json={"confirm": True})
    assert frames.status_code == 200, frames.text
    job = api.post(f"/api/projects/{name}/render", json={}).json()
    job_id = (job.get("job") or job).get("id")
    done = _run_local_job(rt, job_id)
    assert done.status == "completed", done.error_message

    # 6. No stray project was created on the way
    projects_after = {p["name"] for p in api.get("/api/projects").json()["projects"]}
    assert projects_after == projects_before, f"new projects appeared: {projects_after - projects_before}"

    # 7. The series knows which episodes already have a Montage project (so the UI offers "open", not "create")
    eps = {e["number"]: e for e in api.get(f"/api/series/{slug}").json()["episodes"]}
    assert eps[1]["project"] == name and eps[2]["project"] is None
    assert api.get(f"/api/series/{slug}").json()["pilot"]["project"] is None
    # Exporting the same episode again must not silently replace the work
    again = api.post(f"/api/series/{slug}/export", json={"target": "episode", "number": 1})
    assert again.status_code == 409
    kept = rt.montage.store.load(name)
    assert any(b.asset_id for s in kept.scenes for b in s.beats), "stills were lost"

    # 8. Publish folder
    import json as _json

    extra = _json.loads(rt.db.get_job(job_id).extra_json or "{}")
    result = extra.get("result") or {}
    log.append(f"render result keys {sorted(result)}")
    publish = result.get("publish") or {}
    publish_error = result.get("publish_error")
    assert publish or publish_error, "the finished episode was not sent to its publish folder"
    if publish:
        folder = Path(publish["folder"])
        assert folder.parent.name == "Нощна смяна" and folder.name.startswith("Епизод 01 - ")
    assert not publish_error, publish_error
