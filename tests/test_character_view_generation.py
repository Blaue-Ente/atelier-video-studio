import base64

import pytest

from app.characters.views import generate_views, view_prompts
from app.errors import ProviderError, ValidationFailed
from tests.conftest import TINY_PNG

BG = "plain flat light grey studio background with nothing else in it, no scenery, no sky, no buildings, even studio light, no props, no text"
VIEWS5 = ["front", "three_quarter", "side", "back", "closeup"]


def test_prompts_carry_identity_outfit_and_background_for_every_view():
    prompts = view_prompts("a tired courier, grey beard", "yellow raincoat")
    assert list(prompts) == VIEWS5
    for text in prompts.values():
        assert "a tired courier, grey beard" in text and "yellow raincoat" in text
        assert text.endswith(BG)
    assert "head and shoulders" in prompts["closeup"]
    assert "full body" in prompts["front"] and "full body" not in prompts["closeup"]


def test_prompts_name_the_angle_first_and_firmly():
    # Live run (Dec 2026): from a front base image, klein drew "three_quarter" almost frontal, "side" as a
    # three-quarter and "closeup" down to the waist. The angle goes first and is spelled out in degrees.
    prompts = view_prompts("a tired courier", "")
    for view, text in prompts.items():
        assert text.index("a tired courier") > 0, view  # the angle comes before the look
    assert "45 degrees" in prompts["three_quarter"]
    assert "90 degrees" in prompts["side"] and "profile" in prompts["side"]
    assert "face is not visible" in prompts["back"]
    assert "head and shoulders only" in prompts["closeup"] and "fills" in prompts["closeup"]
    assert all("different angle" in text for view, text in prompts.items() if view != "front")


def test_prompts_without_outfit_have_no_dangling_separator():
    assert ", ," not in view_prompts("a courier", "")["front"]


@pytest.fixture
def setup(runtime, fake_image_provider):
    fake_image_provider.model.source = "local"
    runtime.consistency.save_character(
        {"id": "ax", "name": "Ax", "description": "fallback look", "profile": {"identity": "a robot, brass plates", "outfits": {"coat": "storm coat"}}}
    )
    data_url = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode()
    runtime.consistency.add_image("character", "ax", data_url)
    return runtime


def _opts():
    return {"provider": "fake-image", "model": "fake/image"}


@pytest.mark.asyncio
async def test_five_views_two_seeds_each_with_only_the_base_image(setup, fake_image_provider):
    out = await generate_views(setup.image_service, "ax", base_index=0, outfit="coat", **_opts())
    assert list(out) == VIEWS5
    assert all(len(ids) == 2 for ids in out.values())
    calls = fake_image_provider.submitted
    assert len(calls) == 10
    for call in calls:
        assert len(call.input_images) == 1 and call.input_images[0].startswith("data:image/png")
        assert call.character_id is None
        assert "a robot, brass plates" in call.prompt and "storm coat" in call.prompt and BG in call.prompt
    assert len({c.seed for c in calls}) == 10
    assert all(setup.gallery.get(a) for ids in out.values() for a in ids)


@pytest.mark.asyncio
async def test_views_subset_and_errors(setup, fake_image_provider):
    out = await generate_views(setup.image_service, "ax", base_index=0, views=["back"], seeds=1, **_opts())
    assert list(out) == ["back"] and len(fake_image_provider.submitted) == 1


@pytest.mark.asyncio
async def test_bad_input_is_refused_before_any_generation(setup, fake_image_provider):
    with pytest.raises(ValidationFailed, match="Непознат изглед"):
        await generate_views(setup.image_service, "ax", base_index=0, views=["top"], **_opts())
    with pytest.raises(ValidationFailed, match="Няма такава снимка"):
        await generate_views(setup.image_service, "ax", base_index=3, **_opts())
    with pytest.raises(ValidationFailed, match="Няма такава снимка"):
        await generate_views(setup.image_service, "ax", base_index=-1, **_opts())
    assert fake_image_provider.submitted == []


@pytest.mark.asyncio
async def test_a_cloud_model_is_refused(setup, fake_image_provider):
    fake_image_provider.model.source = "live"
    with pytest.raises(ValidationFailed):
        await generate_views(setup.image_service, "ax", base_index=0, **_opts())
    assert fake_image_provider.submitted == []


@pytest.mark.asyncio
async def test_a_failed_seed_is_skipped_and_reported(setup, fake_image_provider):
    real = fake_image_provider.generate
    state = {"n": 0}

    async def flaky(request):
        state["n"] += 1
        if state["n"] == 2:
            raise ProviderError("ComfyUI is not reachable.", status_code=502, kind="provider")
        return await real(request)

    fake_image_provider.generate = flaky
    errors: list[str] = []
    out = await generate_views(setup.image_service, "ax", base_index=0, errors=errors, **_opts())
    assert [len(out[v]) for v in VIEWS5] == [1, 2, 2, 2, 2]
    assert len(errors) == 1 and errors[0].startswith("front:")


def test_route_and_picking(setup, client):
    opts = {"provider": "fake-image", "model": "fake/image"}
    r = client.post("/api/characters/ax/views/generate", json={"base_index": 0, "views": ["front"], "seeds": 1, **opts})
    assert r.status_code == 200
    body = r.json()
    assert list(body["views"]) == ["front"] and len(body["views"]["front"]) == 1 and body["errors"] == []
    assert client.post("/api/characters/ax/views/generate", json={"base_index": 9, **opts}).status_code in (400, 422)
    pick = client.post(
        "/api/characters/ax/references",
        json={"asset_ids": body["views"]["front"], "view": "front", "outfit": "coat"},
    )
    assert pick.status_code == 200
    character = pick.json()["character"]
    assert len(character["image_urls"]) == 2
    assert character["profile"]["views"][-1]["view"] == "front"


@pytest.mark.asyncio
async def test_cli_make_views_prints_asset_ids(setup, fake_image_provider, monkeypatch, capsys):
    import argparse

    import app.characters.views as mod
    from app.cli import _character_cmd

    orig = mod.generate_views

    async def local(images, cid, **kw):
        return await orig(images, cid, **{**kw, "provider": "fake-image", "model": "fake/image"})

    monkeypatch.setattr(mod, "generate_views", local)
    args = argparse.Namespace(character="ax", character_command="make-views", base=0, outfit="default", only_views=["side"], seeds=1)
    assert await _character_cmd(setup, args) == 0
    assert capsys.readouterr().out.startswith("side: ")


@pytest.mark.asyncio
async def test_the_characters_style_text_is_in_every_prompt_without_style_photos(setup, fake_image_provider):
    data_url = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode()
    setup.consistency.save_style({"id": "retro", "name": "Retro anime", "description": "cel shading, muted film palette"})
    setup.consistency.add_image("style", "retro", data_url)
    setup.consistency.save_character(
        {"id": "ax", "name": "Ax", "description": "fallback look", "profile": {"identity": "a robot", "style_id": "retro"}}
    )
    await generate_views(setup.image_service, "ax", base_index=0, seeds=1, **_opts())
    calls = fake_image_provider.submitted
    assert len(calls) == 5
    for call in calls:
        assert "cel shading, muted film palette" in call.prompt and "Retro anime" in call.prompt
        assert len(call.input_images) == 1
        assert call.style_id is None


@pytest.mark.asyncio
async def test_a_character_without_style_keeps_plain_prompts(setup, fake_image_provider):
    await generate_views(setup.image_service, "ax", base_index=0, seeds=1, views=["front"], **_opts())
    assert "[Style" not in fake_image_provider.submitted[0].prompt
