"""One beat's still made on a cloud model: estimate first, then confirm."""

from __future__ import annotations

import pytest

from app.beats import Beat
from app.errors import ValidationFailed
from app.projects import SceneState
from tests.test_beat_cast import _character, _make_project

CAST = [{"id": "axiom", "view": "front", "outfit": "default", "position": ""}]


@pytest.fixture
def cast_project(montage_runtime):
    _character(montage_runtime, "axiom", "tall robot", {"identity": "a tall silver robot"})
    m = montage_runtime.montage
    project = _make_project(montage_runtime, "cloud", cast=["axiom"])
    project.image_provider, project.image_model = "comfyui", "flux2-klein-4b"
    project.scenes = [SceneState(id="s1", title="One", text="Hi.", beats=[
        Beat(id="b1", text="one", prompt="first still", cast=list(CAST), asset_id="old", candidates=["old"]),
        Beat(id="b2", text="two", prompt="again", cast=list(CAST), asset_id="old", reuse_of="b1"),
    ])]
    m.store.save(project)
    return montage_runtime


def _forbid_generate(m, monkeypatch):
    calls = []

    async def boom(payload):
        calls.append(payload)
        raise AssertionError("no provider call expected")

    monkeypatch.setattr(m.images, "generate", boom)
    return calls


async def test_without_confirm_only_an_estimate(cast_project, monkeypatch):
    m = cast_project.montage
    calls = _forbid_generate(m, monkeypatch)
    one = await m.generate_beat_still("cloud", "b1", provider="fake-image", model="fake/image")
    two = await m.generate_beat_still("cloud", "b1", provider="fake-image", model="fake/image", candidates=2)
    assert one["confirm_required"] is True and one["estimate"]["amount_usd"] == pytest.approx(0.02)
    assert two["estimate"]["amount_usd"] == pytest.approx(0.04)
    assert calls == []
    project = m.store.load("cloud")
    assert "cloud_image" not in (project.extra or {})
    assert project.scenes[0].beats[0].candidates == ["old"]


async def test_confirm_makes_the_still_with_cast_references(cast_project, monkeypatch):
    m = cast_project.montage
    seen = []

    async def fake_generate(payload):
        seen.append(payload)
        return {"assets": [{"id": "cloud1"}], "actual_cost": 0.02}

    monkeypatch.setattr(m.images, "generate", fake_generate)
    result = await m.generate_beat_still("cloud", "b1", provider="fake-image", model="fake/image", confirm=True)
    assert len(seen) == 1
    assert seen[0]["provider"] == "fake-image" and seen[0]["model"] == "fake/image"
    assert seen[0]["cast"][0]["id"] == "axiom" and seen[0]["prompt"] == "first still"
    project = m.store.load("cloud")
    first, second = project.scenes[0].beats
    assert first.candidates == ["old", "cloud1"] and first.asset_id == "cloud1"
    assert second.asset_id == "cloud1"  # the reusing beat follows
    assert project.extra["cloud_image"] == {"provider": "fake-image", "model": "fake/image"}
    assert result["asset_id"] == "cloud1" and result["spent_usd"] == pytest.approx(0.02)


async def test_local_model_is_refused_with_or_without_confirm(cast_project, monkeypatch):
    m = cast_project.montage
    calls = _forbid_generate(m, monkeypatch)
    for confirm in (False, True):
        with pytest.raises(ValidationFailed, match="Избери облачен модел."):
            await m.generate_beat_still("cloud", "b1", provider="comfyui", model="flux2-klein-4b", confirm=confirm)
    assert calls == []
    assert "cloud_image" not in (m.store.load("cloud").extra or {})


async def test_failed_generation_changes_nothing(cast_project, monkeypatch):
    from app.errors import ProviderError

    m = cast_project.montage

    async def fake_generate(payload):
        raise ProviderError("blocked")

    monkeypatch.setattr(m.images, "generate", fake_generate)
    with pytest.raises(ProviderError):
        await m.generate_beat_still("cloud", "b1", provider="fake-image", model="fake/image", confirm=True)
    project = m.store.load("cloud")
    assert project.scenes[0].beats[0].asset_id == "old" and "cloud_image" not in (project.extra or {})


def test_route_estimate_confirm_and_404(cast_project, montage_client, monkeypatch):
    m = cast_project.montage
    body = {"provider": "fake-image", "model": "fake/image"}
    url = "/api/projects/cloud/beats/b1/still"
    r = montage_client.post(url, json=body)
    assert r.status_code == 200 and r.json()["confirm_required"] is True
    assert r.json()["estimate"]["amount_usd"] == pytest.approx(0.02)
    assert montage_client.post("/api/projects/cloud/beats/nope/still", json=body).status_code == 404
    assert montage_client.post("/api/projects/nope/beats/b1/still", json=body).status_code == 404

    async def fake_generate(payload):
        return {"assets": [{"id": "cloud1"}], "actual_cost": 0.02}

    monkeypatch.setattr(m.images, "generate", fake_generate)
    r = montage_client.post(url, json={**body, "confirm": True})
    assert r.status_code == 200
    beat = next(b for s in r.json()["project"]["scenes"] for b in s["beats"] if b["id"] == "b1")
    assert beat["asset_id"] == "cloud1"
    local = montage_client.post(url, json={"provider": "comfyui", "model": "flux2-klein-4b", "confirm": True})
    assert local.status_code == 422 or local.status_code == 400


def test_route_confirm_must_be_the_boolean_true(cast_project, montage_client, monkeypatch):
    """"false" or "yes" strings are truthy in Python: only JSON true may spend."""
    calls = _forbid_generate(cast_project.montage, monkeypatch)
    url = "/api/projects/cloud/beats/b1/still"
    for bad in ("false", "true", 1, "yes"):
        r = montage_client.post(url, json={"provider": "fake-image", "model": "fake/image", "confirm": bad})
        assert r.status_code == 200 and r.json()["confirm_required"] is True
    assert calls == []


def test_route_rejects_a_non_numeric_candidates_count(cast_project, montage_client, monkeypatch):
    calls = _forbid_generate(cast_project.montage, monkeypatch)
    body = {"provider": "fake-image", "model": "fake/image", "candidates": "abc"}
    r = montage_client.post("/api/projects/cloud/beats/b1/still", json=body)
    assert 400 <= r.status_code < 500
    assert 400 <= montage_client.post("/api/projects/cloud/frames/estimate", json={"candidates": "abc"}).status_code < 500
    assert 400 <= montage_client.post("/api/projects/cloud/frames", json={"candidates": "abc", "confirm": True}).status_code < 500
    assert calls == []
    ok = montage_client.post("/api/projects/cloud/beats/b1/still", json={**body, "candidates": "2"})
    assert ok.status_code == 200 and ok.json()["candidates"] == 2


def test_parse_candidates():
    from app.montage import parse_candidates

    assert parse_candidates(None) is None and parse_candidates("") is None
    assert parse_candidates("3") == 3 and parse_candidates(2) == 2
    for bad in ("abc", [], True):
        with pytest.raises(ValidationFailed):
            parse_candidates(bad)
