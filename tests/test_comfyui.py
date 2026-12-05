from __future__ import annotations

import json

import httpx
import pytest

from app.errors import ProviderError
from app.providers import comfyui
from app.providers.comfyui import ComfyUIImageProvider, workflow_for, LOCAL_MODELS
from app.schemas import ImageGenerateRequest


PNG = b"\x89PNG\r\n\x1a\nfake"


@pytest.fixture(autouse=True)
def no_real_autostart(monkeypatch):
    """Tests never launch a real ComfyUI: treat the server as already up unless a test says otherwise."""

    async def _up(self):
        return True

    monkeypatch.setattr(ComfyUIImageProvider, "_reachable", _up)


def _request(model: str, **kw) -> ImageGenerateRequest:
    base = dict(provider="comfyui", model=model, prompt="a woman in a kitchen", n=1, width=1000, height=1024)
    base.update(kw)
    return ImageGenerateRequest(**base)


def _fake_server(seen: list[dict], installed: bool = True):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/prompt":
            body = json.loads(request.content)
            seen.append(body)
            return httpx.Response(200, json={"prompt_id": "pid-1", "number": 0, "node_errors": {}})
        if path == "/history/pid-1":
            return httpx.Response(
                200,
                json={"pid-1": {"status": {"status_str": "success", "completed": True}, "outputs": {"9": {"images": [{"filename": "atelier_x_00001_.png", "subfolder": "", "type": "output"}]}}}},
            )
        if path == "/view":
            assert request.url.params["filename"] == "atelier_x_00001_.png"
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        if path.startswith("/models/"):
            folder = path.rsplit("/", 1)[1]
            files = {
                "checkpoints": ["RealVisXL_V5.0_Lightning_fp16.safetensors"] if installed else [],
                "diffusion_models": ["flux-2-klein-4b.safetensors"] if installed else [],
                "text_encoders": ["qwen_3_4b_fp4_flux2.safetensors"] if installed else [],
                "vae": ["flux2-vae.safetensors"] if installed else [],
            }
            return httpx.Response(200, json=files[folder])
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_flux2_workflow_has_all_loaders_and_native_latent():
    graph = workflow_for(LOCAL_MODELS["flux2-klein-4b"], _request("flux2-klein-4b"), seed=7)
    assert graph["1"]["class_type"] == "UNETLoader"
    assert graph["2"]["inputs"]["type"] == "flux2"
    assert graph["6"]["class_type"] == "EmptyFlux2LatentImage"
    # Sizes snap down to multiples of 16: 1000 -> 992.
    assert graph["6"]["inputs"]["width"] == 992 and graph["6"]["inputs"]["height"] == 1024
    sampler = graph["7"]["inputs"]
    assert sampler["steps"] == 4 and sampler["cfg"] == 1.0 and sampler["seed"] == 7


def test_realvis_workflow_uses_checkpoint_and_negative_prompt():
    req = _request("realvisxl-lightning", negative_prompt="cartoon")
    graph = workflow_for(LOCAL_MODELS["realvisxl-lightning"], req, seed=3)
    assert graph["1"]["class_type"] == "CheckpointLoaderSimple"
    assert graph["3"]["inputs"]["text"] == "cartoon"
    assert graph["7"]["inputs"]["positive"] == ["2", 0]
    assert graph["7"]["inputs"]["negative"] == ["3", 0]


@pytest.mark.asyncio
async def test_list_models_reports_installed_files():
    provider = ComfyUIImageProvider(base_url="http://comfy.test", transport=_fake_server([]))
    models = await provider.list_models()
    assert {m.id for m in models} == {"flux2-klein-4b", "realvisxl-lightning"}
    assert all(m.extra["installed"] is True for m in models)
    assert all(m.source == "local" for m in models)


@pytest.mark.asyncio
async def test_list_models_when_server_is_down():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    provider = ComfyUIImageProvider(base_url="http://comfy.test", transport=httpx.MockTransport(handler))
    models = await provider.list_models()
    assert models and all(m.extra["installed"] is None for m in models)


@pytest.mark.asyncio
async def test_generate_submits_polls_and_downloads_png(monkeypatch):
    monkeypatch.setattr(comfyui, "POLL_INTERVAL_SECONDS", 0)
    seen: list[dict] = []
    provider = ComfyUIImageProvider(base_url="http://comfy.test", transport=_fake_server(seen))
    result = await provider.generate(_request("flux2-klein-4b", seed=11))
    assert len(result.images) == 1
    assert result.images[0].data == PNG
    assert result.images[0].mime == "image/png"
    assert result.images[0].seed == 11
    assert seen[0]["prompt"]["7"]["inputs"]["seed"] == 11


@pytest.mark.asyncio
async def test_unreachable_server_is_clear_error():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    provider = ComfyUIImageProvider(base_url="http://comfy.test", transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as exc:
        await provider.generate(_request("flux2-klein-4b"))
    assert "ComfyUI is not reachable" in str(exc.value)


def test_estimate_is_local_and_free():
    provider = ComfyUIImageProvider(base_url="http://comfy.test")
    est = provider.estimate_cost(None, _request("flux2-klein-4b"))
    assert est.known is True and est.amount_usd == 0.0
    assert provider.has_key() is True


def test_default_image_provider_is_comfyui_flux2():
    from app.settings_store import AppSettings

    settings = AppSettings()
    assert settings.default_image_provider == "comfyui"
    assert settings.default_image_model == "flux2-klein-4b"
    # Older settings.json files without the new keys keep the new defaults.
    old = AppSettings.from_dict({"default_provider": "openrouter", "output_dir": "x"})
    assert old.default_image_provider == "comfyui"
    assert old.default_provider == "openrouter"


@pytest.mark.asyncio
async def test_ensure_running_starts_portable_comfyui_when_down(tmp_path, monkeypatch):
    root = tmp_path / "ComfyUI_windows_portable"
    (root / "python_embeded").mkdir(parents=True)
    (root / "python_embeded" / "python.exe").write_bytes(b"")
    (root / "ComfyUI").mkdir()
    (root / "ComfyUI" / "main.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("COMFYUI_DIR", str(root))
    monkeypatch.setattr(comfyui, "START_TIMEOUT_SECONDS", 10.0)
    calls: list[list[str]] = []

    class FakePopen:
        def __init__(self, args, **kwargs):
            calls.append(args)

    monkeypatch.setattr(comfyui.subprocess, "Popen", FakePopen)
    state = {"up": False}

    async def fake_reachable(self):
        if calls:
            state["up"] = True
        return state["up"]

    monkeypatch.setattr(ComfyUIImageProvider, "_reachable", fake_reachable)
    provider = ComfyUIImageProvider(base_url="http://127.0.0.1:8188")
    await provider.ensure_running()
    assert calls and calls[0][0].endswith("python.exe")
    assert "--listen" in calls[0] and "127.0.0.1" in calls[0] and "8188" in calls[0]


@pytest.mark.asyncio
async def test_ensure_running_skips_start_when_already_up(monkeypatch):
    async def up(self):
        return True

    def boom(*args, **kwargs):
        raise AssertionError("must not start ComfyUI when it is already running")

    monkeypatch.setattr(ComfyUIImageProvider, "_reachable", up)
    monkeypatch.setattr(comfyui.subprocess, "Popen", boom)
    await ComfyUIImageProvider(base_url="http://127.0.0.1:8188").ensure_running()


@pytest.mark.asyncio
async def test_ensure_running_explains_missing_install(tmp_path, monkeypatch):
    monkeypatch.setenv("COMFYUI_DIR", str(tmp_path / "nowhere"))

    async def down(self):
        return False

    monkeypatch.setattr(ComfyUIImageProvider, "_reachable", down)
    with pytest.raises(ProviderError) as exc:
        await ComfyUIImageProvider(base_url="http://127.0.0.1:8188").ensure_running()
    assert "not installed" in str(exc.value)



@pytest.mark.asyncio
async def test_klein_declares_three_references():
    provider = ComfyUIImageProvider(base_url="http://comfy.test", transport=_fake_server([]))
    models = {m.id: m for m in await provider.list_models()}
    assert models["flux2-klein-4b"].max_input_images == 3
    assert models["realvisxl-lightning"].max_input_images is None


def _upload_server(seen: list[dict], uploads: list[str]):
    inner = _fake_server(seen)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/upload/image":
            uploads.append(request.content.decode("latin-1"))
            return httpx.Response(200, json={"name": f"up{len(uploads)}.png"})
        return inner.handler(request)

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
@pytest.mark.parametrize("given,expected", [(2, 2), (3, 3), (4, 3)])
async def test_generate_one_uploads_every_reference(monkeypatch, given, expected):
    import base64

    monkeypatch.setattr(comfyui, "POLL_INTERVAL_SECONDS", 0)
    seen: list[dict] = []
    uploads: list[str] = []
    provider = ComfyUIImageProvider(base_url="http://comfy.test", transport=_upload_server(seen, uploads))
    urls = [
        "data:image/png;base64," + base64.b64encode(PNG + bytes([i])).decode("ascii") for i in range(given)
    ]
    await provider.generate(_request("flux2-klein-4b", seed=3, input_images=urls, multi_reference=True))
    assert len(uploads) == expected
    graph = seen[0]["prompt"]
    assert len([n for n in graph.values() if n["class_type"] == "LoadImage"]) == expected


@pytest.mark.asyncio
async def test_legacy_request_uploads_only_the_first_reference(monkeypatch):
    """A legacy request (no cast) carries hero images plus a location: klein still gets only index 0 at 1.0 MP."""
    import base64

    monkeypatch.setattr(comfyui, "POLL_INTERVAL_SECONDS", 0)
    seen: list[dict] = []
    uploads: list[str] = []
    provider = ComfyUIImageProvider(base_url="http://comfy.test", transport=_upload_server(seen, uploads))
    urls = ["data:image/png;base64," + base64.b64encode(PNG + bytes([i])).decode("ascii") for i in range(3)]
    legacy = _request("flux2-klein-4b", seed=3, input_images=urls)
    await provider.generate(legacy)
    assert len(uploads) == 1
    graph = seen[0]["prompt"]
    assert len([n for n in graph.values() if n["class_type"] == "LoadImage"]) == 1
    scales = [n for n in graph.values() if n["class_type"] == "ImageScaleToTotalPixels"]
    assert [s["inputs"]["megapixels"] for s in scales] == [1.0]
    assert graph["4"]["inputs"]["text"] == legacy.prompt
