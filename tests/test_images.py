from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.providers.openrouter_images import OpenRouterImageProvider
from app.runtime import build_runtime
from app.schemas import ImageGenerateRequest
from tests.conftest import TINY_PNG

TINY_B64 = base64.b64encode(TINY_PNG).decode("ascii")

IMAGE_MODELS = {
    "data": [
        {
            "id": "google/gemini-2.5-flash-image",
            "name": "Gemini flash image",
            "architecture": {
                "input_modalities": ["text", "image"],
                "output_modalities": ["image", "text"],
                "pricing": {"prompt": "0", "completion": "0", "image": "0.03"},
            },
            "supported_parameters": {
                "aspect_ratio": {"type": "enum", "values": ["1:1", "16:9", "9:16"]},
                "n": {"type": "range", "min": 1, "max": 4},
                "seed": True,
            },
        }
    ]
}


def _runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATELIER_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    rt = build_runtime(skip_disk_providers=True, include_openrouter=True, load_env=False)
    rt.secrets.set("openrouter", "sk-or-v1-TESTKEYNOTREAL000")
    return rt


@pytest.mark.asyncio
async def test_openrouter_images_api_and_list(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/models"):
            assert request.url.params.get("output_modalities") == "image"
            return httpx.Response(200, json=IMAGE_MODELS)
        if request.method == "POST" and path.endswith("/images"):
            body = json.loads(request.content)
            assert body["model"] == "google/gemini-2.5-flash-image"
            assert body["n"] == 2
            assert body["aspect_ratio"] == "16:9"
            assert body["seed"] == 7
            assert body["input_references"]
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"b64_json": TINY_B64},
                        {"b64_json": TINY_B64},
                    ],
                    "usage": {"cost": 0.06},
                },
            )
        return httpx.Response(500, json={"error": {"message": f"unexpected {request.method} {path}"}})

    rt = _runtime(tmp_path, monkeypatch)
    provider = OpenRouterImageProvider(
        rt.secrets, rt.paths.cache_dir, transport=httpx.MockTransport(handler)
    )
    models = await provider.list_models(force_refresh=True)
    assert models[0].id == "google/gemini-2.5-flash-image"
    assert "16:9" in models[0].supported_aspect_ratios
    result = await provider.generate(
        ImageGenerateRequest(
            provider="openrouter",
            model="google/gemini-2.5-flash-image",
            prompt="a red apple",
            n=2,
            aspect_ratio="16:9",
            seed=7,
            input_images=["data:image/png;base64," + TINY_B64],
        )
    )
    assert len(result.images) == 2
    assert result.images[0].data.startswith(b"\x89PNG")
    assert result.cost_usd == 0.06


@pytest.mark.asyncio
async def test_openrouter_chat_completions_fallback(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/models"):
            return httpx.Response(200, json=IMAGE_MODELS)
        if request.method == "POST" and path.endswith("/images"):
            return httpx.Response(404, json={"error": {"message": "not found"}})
        if request.method == "POST" and path.endswith("/chat/completions"):
            body = json.loads(request.content)
            assert body["modalities"] == ["image", "text"]
            assert body["messages"][0]["content"]
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "images": [
                                    {"image_url": {"url": f"data:image/png;base64,{TINY_B64}"}}
                                ]
                            }
                        }
                    ],
                    "usage": {"cost": 0.03},
                },
            )
        return httpx.Response(500, json={"error": {"message": f"unexpected {path}"}})

    rt = _runtime(tmp_path, monkeypatch)
    provider = OpenRouterImageProvider(
        rt.secrets, rt.paths.cache_dir, transport=httpx.MockTransport(handler)
    )
    result = await provider.generate(
        ImageGenerateRequest(
            provider="openrouter",
            model="google/gemini-2.5-flash-image",
            prompt="portrait",
        )
    )
    assert len(result.images) == 1
    assert result.cost_usd == 0.03


@pytest.mark.asyncio
async def test_image_service_character_and_gallery(runtime, fake_image_provider):
    character = runtime.consistency.save_character(
        {
            "name": "EJ Bailey",
            "description": "short black hair, silver streak, leather jacket",
            "seed": 42,
            "images": [f"data:image/png;base64,{TINY_B64}"],
        }
    )
    style = runtime.consistency.save_style(
        {"name": "Wet neon", "description": "cyan-magenta rain, anamorphic"}
    )
    result = await runtime.image_service.generate(
        {
            "provider": "fake-image",
            "model": "fake/image",
            "prompt": "walking through an alley",
            "n": 1,
            "aspect_ratio": "16:9",
            "character_id": character.id,
            "style_id": style.id,
        }
    )
    assert result["job"]["status"] == "completed"
    assert result["actual_cost"] == 0.02
    req = fake_image_provider.submitted[0]
    assert "[Character: EJ Bailey]" in req.prompt
    assert "leather jacket" in req.prompt
    assert "[Style: Wet neon]" in req.prompt
    assert "walking through an alley" in req.prompt
    assert req.seed == 42
    assert req.input_images
    assets = runtime.gallery.list(kind="image")
    assert len(assets) == 1
    assert assets[0].character_id == character.id
    listed = runtime.gallery.list(tag=f"character:{character.id}")
    assert listed


def test_image_estimate_and_generate_http(client):
    estimate = client.post(
        "/api/images/estimate",
        json={"provider": "fake-image", "model": "fake/image", "prompt": "lamp", "n": 2},
    )
    assert estimate.status_code == 200
    body = estimate.json()["estimate"]
    assert body["known"] is True
    assert body["amount_usd"] == 0.04
    created = client.post(
        "/api/images",
        json={"provider": "fake-image", "model": "fake/image", "prompt": "lamp", "n": 2},
    )
    assert created.status_code == 200
    payload = created.json()
    assert len(payload["assets"]) == 2
    gallery = client.get("/api/assets?kind=image")
    assert gallery.status_code == 200
    assert len(gallery.json()["assets"]) == 2


async def _cast_runtime(montage_runtime, tmp_path):
    store = montage_runtime.consistency
    for cid, name, seed in (("axiom", "AXIOM", 11), ("wren", "WREN", 22)):
        store.save_character({"id": cid, "name": name, "description": f"{name} desc", "seed": seed,
                              "profile": {"identity": f"{name} identity"}})
        store.add_image("character", cid, "data:image/png;base64," + TINY_B64, view="front")
        store.add_image("character", cid, "data:image/png;base64," + TINY_B64, view="side")
    return montage_runtime.image_service


@pytest.mark.asyncio
async def test_prepare_with_cast_numbers_images(montage_runtime, tmp_path):
    images = await _cast_runtime(montage_runtime, tmp_path)
    cast = [{"id": "axiom", "view": "side", "outfit": "default", "position": "left"},
            {"id": "wren", "view": "front", "outfit": "default", "position": "right"}]
    request, _model, _est = await images.prepare(
        {"provider": "comfyui", "model": "flux2-klein-4b", "prompt": "in a garage", "cast": cast,
         "character_id": "axiom"}
    )
    assert len(request.input_images) == 2
    assert request.prompt.startswith("AXIOM from image 1 (AXIOM identity) on the left of the frame. WREN from image 2")
    assert request.prompt.endswith("in a garage")
    assert request.character_id is None and request.seed == 11 and request.refs_trimmed is False
    assert request.to_public_dict()["refs_trimmed"] is False


@pytest.mark.asyncio
async def test_prepare_with_cast_trims_to_model_limit_and_skips_unknown_ids(montage_runtime, tmp_path):
    images = await _cast_runtime(montage_runtime, tmp_path)
    images.registry.get("fake-image").model.max_input_images = 1
    cast = [{"id": "axiom"}, {"id": "gone-forever"}, {"id": "wren"}]
    request, _model, _est = await images.prepare(
        {"provider": "fake-image", "model": "fake/image", "prompt": "x", "cast": cast, "seed": 5}
    )
    assert len(request.input_images) == 1 and request.refs_trimmed is True
    assert "AXIOM from image 1" in request.prompt and "WREN (WREN identity)" in request.prompt
    assert "gone-forever" not in request.prompt and request.seed == 5


@pytest.mark.asyncio
async def test_prepare_with_cast_accepts_a_non_string_id(montage_runtime, tmp_path):
    images = await _cast_runtime(montage_runtime, tmp_path)
    store = montage_runtime.consistency
    store.save_character({"id": "7", "name": "SEVEN", "description": "d", "seed": 77,
                          "profile": {"identity": "SEVEN identity"}})
    store.add_image("character", "7", "data:image/png;base64," + TINY_B64, view="front")
    request, _model, _est = await images.prepare(
        {"provider": "fake-image", "model": "fake/image", "prompt": "x", "cast": [{"id": 7}]}
    )
    assert len(request.input_images) == 1 and request.seed == 77
    assert request.prompt.startswith("SEVEN from image 1")


@pytest.mark.asyncio
async def test_prepare_with_three_cast_and_location_on_klein_drops_the_location(montage_runtime, tmp_path):
    # Measured on the RTX 2050 (Dec 2026): klein holds three references in about 55 s per still.
    images = await _cast_runtime(montage_runtime, tmp_path)
    store = montage_runtime.consistency
    store.save_character({"id": "bolt", "name": "Bolt", "description": "d", "seed": 33,
                          "profile": {"identity": "stray dog"}})
    store.add_image("character", "bolt", "data:image/png;base64," + TINY_B64, view="front")
    asset = montage_runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png")
    payload = {"provider": "comfyui", "model": "flux2-klein-4b", "prompt": "in a garage",
               "cast": [{"id": "axiom"}, {"id": "wren"}, {"id": "bolt"}],
               "reference_asset_ids": [asset.id]}
    request, model, _est = await images.prepare(payload)
    assert model.max_input_images == 3
    assert len(request.input_images) == 3 and request.refs_trimmed is True
    assert "Background and light" not in request.prompt
    assert "AXIOM from image 1" in request.prompt and "WREN from image 2" in request.prompt
    assert "Bolt from image 3" in request.prompt


@pytest.mark.asyncio
async def test_prepare_with_two_cast_and_location_on_klein_keeps_the_location(montage_runtime, tmp_path):
    images = await _cast_runtime(montage_runtime, tmp_path)
    asset = montage_runtime.gallery.ingest_bytes(TINY_PNG, kind="image", mime="image/png")
    payload = {"provider": "comfyui", "model": "flux2-klein-4b", "prompt": "in a garage",
               "cast": [{"id": "axiom"}, {"id": "wren"}], "reference_asset_ids": [asset.id]}
    request, _model, _est = await images.prepare(payload)
    assert len(request.input_images) == 3 and request.refs_trimmed is False
    assert "Background and light as in image 3" in request.prompt


@pytest.mark.asyncio
async def test_prepare_with_cast_on_model_without_input_images_is_text_only(montage_runtime, tmp_path):
    images = await _cast_runtime(montage_runtime, tmp_path)
    images.registry.get("fake-image").model.input_images = False
    request, _model, _est = await images.prepare(
        {"provider": "fake-image", "model": "fake/image", "prompt": "x", "cast": [{"id": "axiom"}]}
    )
    assert request.input_images == [] and request.refs_trimmed is True
    assert request.prompt.startswith("AXIOM (AXIOM identity)")


@pytest.mark.asyncio
async def test_prepare_without_cast_is_unchanged(montage_runtime, tmp_path):
    images = await _cast_runtime(montage_runtime, tmp_path)
    request, _model, _est = await images.prepare(
        {"provider": "fake-image", "model": "fake/image", "prompt": "in a garage", "character_id": "axiom"}
    )
    assert request.prompt == "[Character: AXIOM] AXIOM desc\n\nin a garage"
    assert len(request.input_images) == 2 and request.character_id == "axiom"
    assert request.seed == 11 and request.refs_trimmed is False
    for empty in (None, []):
        again, _m, _e = await images.prepare(
            {"provider": "fake-image", "model": "fake/image", "prompt": "in a garage", "character_id": "axiom",
             "cast": empty}
        )
        assert again.prompt == request.prompt and again.input_images == request.input_images
