"""One refused still (e.g. a provider's content filter) must not throw away the stills already made."""

from __future__ import annotations

from app.beats import Beat
from app.errors import ProviderError
from app.projects import SceneState


async def test_a_refused_still_keeps_the_others_and_is_reported(montage_runtime, monkeypatch):
    m = montage_runtime.montage
    project = m.save_project({"name": "Partial", "script": "# P\n\n## One\n\nHi.",
                              "image_provider": "comfyui", "image_model": "flux2-klein-4b"})
    project = m.store.load(project.name)
    project.scenes = [SceneState(id="s1", title="One", text="Hi.", beats=[
        Beat(id="b1", text="one", prompt="a lighthouse"),
        Beat(id="b2", text="two", prompt="a flagged prompt"),
        Beat(id="b3", text="three", prompt="a ramen stall"),
    ])]
    m.store.save(project)

    calls = []

    async def fake_generate(payload):
        calls.append(payload["prompt"])
        if "flagged" in payload["prompt"]:
            raise ProviderError("Black Forest Labs blocked this request: it was flagged.")
        return {"assets": [{"id": f"asset-{len(calls)}"}], "actual_cost": 0.01}

    monkeypatch.setattr(m.images, "generate", fake_generate)
    result = await m.generate_beat_frames(project.name, confirm=True)

    assert len(calls) == 3  # carried on past the refused beat
    assert [f["beat_id"] for f in result["filled"]] == ["b1", "b3"]
    assert result["failed"][0]["beat_id"] == "b2" and "blocked" in result["failed"][0]["error"]
    saved = {b.id: b.asset_id for s in m.store.load(project.name).scenes for b in s.beats}
    assert saved == {"b1": "asset-1", "b2": None, "b3": "asset-3"}
    assert abs(result["spent_usd"] - 0.02) < 1e-9
