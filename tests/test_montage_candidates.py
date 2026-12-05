"""Several candidate stills per beat; the owner picks one."""

from __future__ import annotations

import pytest

from app.beats import Beat
from app.errors import ProviderError
from app.montage import candidates_for
from app.projects import SceneState
from tests.test_beat_cast import _character, _make_project

CAST = [{"id": "axiom", "view": "front", "outfit": "default", "position": ""}]


def test_default_candidates():
    assert candidates_for(Beat(id="a", text="", cast=CAST), None) == 2
    assert candidates_for(Beat(id="a", text=""), None) == 1


def test_candidates_are_clamped():
    beat = Beat(id="a", text="", cast=CAST)
    assert candidates_for(beat, 9) == 3 and candidates_for(beat, 0) == 1 and candidates_for(beat, 2) == 2


def test_beat_round_trips_candidates():
    beat = Beat(id="a", text="", candidates=["x", "y"])
    assert Beat.from_dict(beat.to_dict()).candidates == ["x", "y"]
    assert Beat.from_dict({"id": "a"}).candidates == []


@pytest.fixture
def cast_project(montage_runtime):
    _character(montage_runtime, "axiom", "tall robot", {"identity": "a tall silver robot"})
    m = montage_runtime.montage
    project = _make_project(montage_runtime, "cand", cast=["axiom"])
    project.image_provider, project.image_model = "fake-image", "fake/image"
    project.scenes = [SceneState(id="s1", title="One", text="Hi.", beats=[
        Beat(id="b1", text="one", prompt="first still", cast=list(CAST)),
        Beat(id="b2", text="two", prompt="second still", cast=list(CAST)),
    ])]
    m.store.save(project)
    return montage_runtime


async def test_estimate_counts_every_candidate(cast_project):
    m = cast_project.montage
    one = await m.estimate_beat_frames("cand", candidates=1)
    two = await m.estimate_beat_frames("cand")  # cast beats default to 2
    assert one["estimate"]["amount_usd"] == pytest.approx(0.04)
    assert two["estimate"]["amount_usd"] == pytest.approx(0.08)
    assert [b["candidates"] for b in two["beats"]] == [2, 2]


async def test_generate_keeps_candidates_and_picks_first(cast_project, monkeypatch):
    m = cast_project.montage
    seeds = []

    async def fake_generate(payload):
        seeds.append(payload["seed"])
        return {"assets": [{"id": f"a{len(seeds)}"}], "actual_cost": 0.02}

    monkeypatch.setattr(m.images, "generate", fake_generate)
    result = await m.generate_beat_frames("cand", confirm=True)
    beats = {b.id: b for s in m.store.load("cand").scenes for b in s.beats}
    assert beats["b1"].candidates == ["a1", "a2"] and beats["b1"].asset_id == "a1"
    assert beats["b2"].candidates == ["a3", "a4"] and beats["b2"].asset_id == "a3"
    assert seeds[1] == seeds[0] + 1 and seeds[3] == seeds[2] + 1
    assert seeds[0] != seeds[2]
    assert result["failed"] == [] and result["spent_usd"] == pytest.approx(0.08)


async def test_one_failed_candidate_keeps_the_other(cast_project, monkeypatch):
    m = cast_project.montage
    calls = []

    async def fake_generate(payload):
        calls.append(payload["prompt"])
        if len(calls) == 1:
            raise ProviderError("blocked")
        return {"assets": [{"id": f"a{len(calls)}"}], "actual_cost": 0.0}

    monkeypatch.setattr(m.images, "generate", fake_generate)
    result = await m.generate_beat_frames("cand", confirm=True, candidates=2)
    beats = {b.id: b for s in m.store.load("cand").scenes for b in s.beats}
    assert beats["b1"].candidates == ["a2"] and beats["b1"].asset_id == "a2"
    assert result["failed"] == []


async def test_beat_fails_only_when_every_candidate_fails(cast_project, monkeypatch):
    m = cast_project.montage

    async def fake_generate(payload):
        raise ProviderError("blocked")

    monkeypatch.setattr(m.images, "generate", fake_generate)
    result = await m.generate_beat_frames("cand", confirm=True, candidates=2)
    assert [f["beat_id"] for f in result["failed"]] == ["b1", "b2"]
    beats = [b for s in m.store.load("cand").scenes for b in s.beats]
    assert all(b.asset_id is None and b.candidates == [] for b in beats)


async def test_rerun_replaces_candidates(cast_project, monkeypatch):
    m = cast_project.montage
    project = m.store.load("cand")
    beat = project.scenes[0].beats[0]
    beat.candidates = ["old1", "old2"]
    m.store.save(project)
    n = 0

    async def fake_generate(payload):
        nonlocal n
        n += 1
        return {"assets": [{"id": f"new{n}"}], "actual_cost": 0.0}

    monkeypatch.setattr(m.images, "generate", fake_generate)
    await m.generate_beat_frames("cand", confirm=True, candidates=2)
    first = m.store.load("cand").scenes[0].beats[0]
    assert first.candidates == ["new1", "new2"] and first.asset_id == "new1"


def test_picking_a_candidate_keeps_the_list(montage_client, cast_project, tmp_path):
    m = cast_project.montage
    ids = []
    for i in range(2):
        photo = tmp_path / f"c{i}.png"
        photo.write_bytes(b"png")
        ids.append(cast_project.gallery.ingest_path(photo, kind="image", source="upload").id)
    project = m.store.load("cand")
    project.scenes[0].beats[0].candidates = list(ids)
    project.scenes[0].beats[0].asset_id = ids[0]
    m.store.save(project)
    res = montage_client.put("/api/projects/cand/beats/b1/media", json={"asset_id": ids[1]})
    assert res.status_code == 200
    beat = m.store.load("cand").scenes[0].beats[0]
    assert beat.asset_id == ids[1] and beat.candidates == ids


def test_picking_a_candidate_is_followed_by_reusing_beats(montage_client, cast_project, tmp_path):
    m = cast_project.montage
    ids = []
    for i in range(3):
        photo = tmp_path / f"r{i}.png"
        photo.write_bytes(b"png")
        ids.append(cast_project.gallery.ingest_path(photo, kind="image", source="upload").id)
    c1, c2, x = ids
    project = m.store.load("cand")
    a = Beat(id="a", text="a", candidates=[c1, c2], asset_id=c1)
    b = Beat(id="b", text="b", reuse_of="a", asset_id=c1)
    c = Beat(id="c", text="c", reuse_of="b", asset_id=c1)
    d = Beat(id="d", text="d", reuse_of="a", asset_id=x)  # the owner's own media
    e = Beat(id="e", text="e", reuse_of="a")  # not filled yet
    project.scenes = [SceneState(id="s1", title="One", text="Hi.", beats=[a, b, c, d, e])]
    m.store.save(project)
    assert montage_client.put("/api/projects/cand/beats/a/media", json={"asset_id": c2}).status_code == 200
    got = {b.id: b.asset_id for s in m.store.load("cand").scenes for b in s.beats}
    assert got == {"a": c2, "b": c2, "c": c2, "d": x, "e": c2}


async def _cap_after_first(m, monkeypatch):
    from app.errors import SpendCapExceeded

    calls = []

    async def fake_generate(payload):
        calls.append(payload)
        if len(calls) == 2:
            raise SpendCapExceeded("cap reached")
        return {"assets": [{"id": f"a{len(calls)}"}], "actual_cost": 0.02}

    monkeypatch.setattr(m.images, "generate", fake_generate)
    return calls


async def test_cap_error_keeps_the_paid_candidate_in_frames(cast_project, monkeypatch):
    from app.errors import SpendCapExceeded

    m = cast_project.montage
    calls = await _cap_after_first(m, monkeypatch)
    with pytest.raises(SpendCapExceeded):
        await m.generate_beat_frames("cand", confirm=True, candidates=2)
    beats = {b.id: b for s in m.store.load("cand").scenes for b in s.beats}
    assert beats["b1"].asset_id == "a1" and beats["b1"].candidates == ["a1"]
    assert beats["b2"].asset_id is None
    assert len(calls) == 2  # nothing generated after the cap


async def test_cap_error_keeps_the_paid_candidate_in_a_single_still(cast_project, monkeypatch):
    from app.errors import SpendCapExceeded

    m = cast_project.montage
    await _cap_after_first(m, monkeypatch)
    with pytest.raises(SpendCapExceeded):
        await m.generate_beat_still("cand", "b1", provider="fake-image", model="fake/image", candidates=2, confirm=True)
    beat = m.store.load("cand").scenes[0].beats[0]
    assert beat.asset_id == "a1" and beat.candidates == ["a1"]
