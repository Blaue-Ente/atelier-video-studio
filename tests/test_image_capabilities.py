import asyncio

from app.image_capabilities import reference_note, reference_support
from app.providers.comfyui import ComfyUIImageProvider
from app.schemas import ImageModel


def _m(**kw):
    base = dict(id="m", name="M", provider="comfyui")
    base.update(kw)
    return ImageModel(**base)


def test_support_levels():
    assert reference_support(_m(input_images=True)) == "yes"
    assert reference_support(_m(input_images=False)) == "no"
    assert reference_support(_m(input_images=None)) == "limited"


def test_note_for_local_model_without_references():
    note = reference_note(_m(id="realvisxl-lightning", input_images=False), character_has_refs=True)
    assert "не използва референтните снимки" in note
    assert "облачен модел" in note


def test_no_note_when_character_has_no_photos_and_model_is_plain():
    assert reference_note(_m(input_images=False), character_has_refs=False) is None


def test_note_when_character_has_no_photos_but_model_supports_references():
    note = reference_note(_m(input_images=True), character_has_refs=False)
    assert "няма референтни снимки" in note


def test_local_models_declare_reference_support():
    provider = ComfyUIImageProvider(base_url="http://comfy.test")

    async def fake_installed(self):
        return {}

    provider._installed_files = fake_installed.__get__(provider)
    models = {m.id: m for m in asyncio.run(provider.list_models())}
    assert models["flux2-klein-4b"].input_images is True
    assert models["realvisxl-lightning"].input_images is False
