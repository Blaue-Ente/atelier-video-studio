import asyncio
import base64

import httpx
import pytest

from app.errors import ProviderError
from app.providers import comfyui
from app.providers.comfyui import ComfyUIImageProvider
from app.providers.comfyui_reference import upload_reference
from tests.conftest import TINY_PNG

DATA_URL = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode()


@pytest.fixture(autouse=True)
def offline_comfyui(monkeypatch):
    async def none_installed(self):
        return {}

    monkeypatch.setattr(ComfyUIImageProvider, "_installed_files", none_installed)


def test_non_numeric_portrait_count_is_a_clear_400(client):
    cid = client.post("/api/characters", json={"name": "Cnt"}).json()["character"]["id"]
    res = client.post(f"/api/characters/{cid}/portraits", json={"count": "abc", "confirm": False})
    assert res.status_code == 400


def test_non_dict_profile_is_a_clear_400(client):
    res = client.post("/api/characters", json={"name": "Prof", "profile": "oops"})
    assert res.status_code == 400


@pytest.mark.asyncio
async def test_reference_upload_errors_become_provider_errors():
    def server_error(request):
        return httpx.Response(500, text="boom")

    def down(request):
        raise httpx.ConnectError("refused", request=request)

    for handler in (server_error, down):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(ProviderError):
                await upload_reference(client, "http://comfy.test", b"png")


@pytest.mark.asyncio
async def test_concurrent_requests_start_comfyui_once(tmp_path, monkeypatch):
    root = tmp_path / "portable"
    (root / "python_embeded").mkdir(parents=True)
    (root / "python_embeded" / "python.exe").write_bytes(b"")
    (root / "ComfyUI").mkdir()
    (root / "ComfyUI" / "main.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("COMFYUI_DIR", str(root))
    started = []

    class FakePopen:
        def __init__(self, args, **kwargs):
            started.append(args)

    async def reachable(self):
        answer = bool(started)  # the probe answers from the state when it was sent
        await asyncio.sleep(0)  # a real HTTP probe yields; both callers see "down" before either starts it
        return answer

    monkeypatch.setattr(comfyui.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(ComfyUIImageProvider, "_reachable", reachable)
    provider = ComfyUIImageProvider(base_url="http://127.0.0.1:8188")
    await asyncio.gather(provider.ensure_running(), provider.ensure_running())
    assert len(started) == 1


@pytest.mark.asyncio
async def test_style_photos_are_not_used_as_the_character_reference(runtime):
    style = runtime.consistency.save_style({"name": "Noir"})
    runtime.consistency.add_image("style", style.id, DATA_URL)
    request, _model, _cost = await runtime.image_service.prepare(
        {"provider": "comfyui", "model": "flux2-klein-4b", "prompt": "a street", "style_id": style.id}
    )
    assert request.input_images == []


def test_foreign_origin_cannot_change_state(client):
    body = {"ai_assist_enabled": True}
    blocked = client.put("/api/settings", json=body, headers={"Origin": "http://evil.example"})
    assert blocked.status_code == 403
    assert client.get("/api/settings").json()["settings"]["ai_assist_enabled"] is False


def test_local_origin_and_plain_clients_still_work(client):
    ok = client.put("/api/settings", json={"ai_assist_enabled": True}, headers={"Origin": "http://127.0.0.1:8765"})
    assert ok.status_code == 200
    also_ok = client.put("/api/settings", json={"ai_assist_enabled": False}, headers={"Origin": "http://localhost:8765"})
    assert also_ok.status_code == 200
    assert client.put("/api/settings", json={"ai_assist_enabled": True}).status_code == 200  # no Origin: CLI, scripts


def _asset(runtime):
    return runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png", title="portrait", source="generated")


class _CandidateImages:
    """Fake image service: one generated portrait per call; records reference additions."""

    def __init__(self, asset_id):
        self.asset_id = asset_id
        self.added = []
        self.consistency = type(
            "C",
            (),
            {
                "get_character": lambda s, _id: __import__("app.schemas", fromlist=["ConsistencyEntity"]).ConsistencyEntity(
                    id="h", name="H", description="d"
                ),
                "add_image": lambda s, *a: self.added.append(a),
            },
        )()

    async def generate(self, payload):
        return {"assets": [{"id": self.asset_id, "path": "unused.png"}]}


@pytest.mark.asyncio
async def test_portraits_are_candidates_and_do_not_become_references_on_their_own():
    from app.characters.generator import generate_portraits

    images = _CandidateImages("a1")
    out = await generate_portraits("h", count=2, confirm=True, images=images)
    assert out["asset_ids"] == ["a1", "a1"]
    assert images.added == []


def test_only_chosen_portraits_become_references_and_can_be_removed(client, runtime):
    cid = client.post("/api/characters", json={"name": "Pick"}).json()["character"]["id"]
    asset = _asset(runtime)
    res = client.post(f"/api/characters/{cid}/references", json={"asset_ids": [asset.id]})
    assert res.status_code == 200, res.text
    assert res.json()["character"]["image_count"] == 1
    gone = client.delete(f"/api/characters/{cid}/images/0")
    assert gone.status_code == 200
    assert gone.json()["character"]["image_count"] == 0
