"""Writers room over HTTP and the CLI."""

from __future__ import annotations

import time

import pytest

from tests.test_writers import BUILTIN_FORMATS, FakeWriterLLM


@pytest.fixture
def api(montage_client, montage_runtime):
    fake = FakeWriterLLM()
    montage_runtime.montage.llm.chat_fn = fake
    montage_client.fake = fake
    return montage_client


def _create(api, **overrides):
    payload = {"title": "Мо и Пип", "idea": "two friends fix things", "mode": "episodic",
               "format_id": "sitcom-shorts", "episode_count": 3, "episode_minutes": 1}
    payload.update(overrides)
    res = api.post("/api/series", json=payload)
    assert res.status_code == 200, res.text
    return res.json()["series"]["slug"]


def _wait(api, slug, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = api.get(f"/api/series/{slug}").json()
        if data["series"]["progress"]["state"] != "running":
            return data
        time.sleep(0.05)
    raise AssertionError("generation did not finish")


def test_formats_listed(api):
    ids = {f["id"] for f in api.get("/api/writing-formats").json()["formats"]}
    assert BUILTIN_FORMATS <= ids


def test_create_uses_settings_default_tier_and_checks_format(api):
    api.put("/api/settings", json={"writer_default_tier": "local",
                                   "writer_tiers": {"local": "ollama:qwen2.5:14b"}})
    slug = _create(api)
    assert slug == "mo-i-pip"
    data = api.get(f"/api/series/{slug}").json()
    assert data["series"]["writer_tier"] == "local"
    assert data["models"]["write"] == "ollama:qwen2.5:14b"
    assert api.post("/api/series", json={"title": "X", "format_id": "nope"}).status_code == 404
    assert slug in {s["slug"] for s in api.get("/api/series").json()["series"]}


def test_generate_all_then_busy_and_done(api):
    slug = _create(api)
    res = api.post(f"/api/series/{slug}/generate", json={"stage": "all"})
    assert res.status_code == 200 and res.json()["progress"]["state"] == "running"
    second = api.post(f"/api/series/{slug}/generate", json={"stage": "all"})
    assert second.status_code in (200, 409)  # 409 while still running; the fake may already be done
    data = _wait(api, slug)
    assert data["series"]["progress"]["state"] == "done"
    assert [e["number"] for e in data["episodes"]] == [1, 2, 3]
    assert data["bible"]["logline"] and len(data["outline"]["episodes"]) == 3
    assert data["pilot"]["script"].startswith("# ") and data["pilot"]["status"] == "pending"


def test_edit_review_and_export(api):
    slug = _create(api)
    api.post(f"/api/series/{slug}/generate", json={"stage": "all"})
    _wait(api, slug)
    res = api.put(f"/api/series/{slug}/episodes/1", json={"script": "# Mine\n\n## A\n\nhand written text"})
    assert res.status_code == 200
    episode = next(e for e in api.get(f"/api/series/{slug}").json()["episodes"] if e["number"] == 1)
    assert episode["edited"] is True and episode["script"].startswith("# Mine")
    review = api.post(f"/api/series/{slug}/pilot/review", json={"approved": False, "notes": "brighter, slower"})
    series = review.json()["series"]
    assert series["pilot"]["status"] == "rejected" and "brighter, slower" in series["feedback"]
    export = api.post(f"/api/series/{slug}/export", json={"target": "episode", "number": 1})
    assert export.status_code == 200 and export.json()["project"] == f"{slug}-e01"
    assert api.get(f"/api/projects/{slug}-e01").status_code == 200
    again = api.post(f"/api/series/{slug}/export", json={"target": "episode", "number": 1})
    assert again.status_code == 409
    assert api.post(f"/api/series/{slug}/export", json={"target": "pilot"}).json()["project"] == f"{slug}-pilot"


def test_put_bible_yaml(api):
    slug = _create(api)
    ok = api.put(f"/api/series/{slug}", json={"bible": "logline: A fox and a mole\ncharacters:\n  - name: Pip\n"})
    assert ok.status_code == 200
    assert api.get(f"/api/series/{slug}").json()["bible"]["characters"][0]["name"] == "Pip"
    bad = api.put(f"/api/series/{slug}", json={"bible": "logline: [unclosed"})
    assert bad.status_code == 400 and "YAML" in bad.json()["error"]["message"]
    settings = api.put(f"/api/series/{slug}", json={"episode_count": 5, "title": "Renamed"})
    assert settings.json()["series"]["episode_count"] == 5


def test_delete_series(api):
    slug = _create(api)
    assert api.delete(f"/api/series/{slug}").status_code == 200
    assert api.get(f"/api/series/{slug}").status_code == 404


# ---------- Task 8: CLI ----------


def test_cli_series_flow(montage_runtime, monkeypatch, capsys):
    import json

    import app.cli as cli

    montage_runtime.montage.llm.chat_fn = FakeWriterLLM()
    monkeypatch.setattr(cli, "build_runtime", lambda *a, **k: montage_runtime)

    assert cli.main(["series", "formats"]) == 0
    assert "sitcom-shorts" in capsys.readouterr().out

    code = cli.main(["series", "new", "--title", "Fox Tales", "--idea", "a fox", "--mode", "serial",
                     "--format", "micro-series", "--episodes", "2", "--minutes", "1", "--json"])
    assert code == 0
    slug = json.loads(capsys.readouterr().out)["slug"]
    assert slug == "fox-tales"

    assert cli.main(["series", "generate", slug, "--stage", "all"]) == 0
    captured = capsys.readouterr()
    assert "episodes" in captured.err

    assert cli.main(["series", "show", slug, "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert [e["number"] for e in shown["episodes"]] == [1, 2]

    assert cli.main(["series", "pilot-review", slug, "--reject", "--notes", "more jokes"]) == 0
    capsys.readouterr()
    assert "more jokes" in montage_runtime.series.load(slug).feedback

    assert cli.main(["series", "export", slug, "--episode", "1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["project"] == f"{slug}-e01"
    assert cli.main(["series", "export", slug, "--episode", "1"]) == 1  # exists, no --overwrite
    assert "вече съществува" in capsys.readouterr().err

    assert cli.main(["series", "list"]) == 0
    assert slug in capsys.readouterr().out


def test_cli_prints_cyrillic_to_a_cp1252_pipe(montage_runtime, monkeypatch):
    """On Windows a piped stdout is cp1252; an agent reading the CLI must still get Bulgarian text."""
    import io
    import sys

    import app.cli as cli

    monkeypatch.setattr(cli, "build_runtime", lambda *a, **k: montage_runtime)
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    assert cli.main(["series", "formats"]) == 0
    sys.stdout.flush()
    assert "Весели случки" in raw.getvalue().decode("utf-8")
