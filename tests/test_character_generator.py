import pytest
from pydantic import ValidationError

from app.characters.generator import CharacterProfile, generate_portraits
from app.errors import ProviderError
from app.schemas import ConsistencyEntity


class _Consistency:
    def get_character(self, entity_id):
        return ConsistencyEntity(id=entity_id, name="Hero", description="a tired courier in a yellow raincoat")


class _FakeImages:
    def __init__(self, error=None):
        self.calls = 0
        self.error = error
        self.consistency = _Consistency()

    async def generate(self, payload):
        self.calls += 1
        if self.error:
            raise self.error
        return {"assets": []}


def test_profile_requires_name_and_description():
    with pytest.raises(ValidationError):
        CharacterProfile.model_validate({"name": "", "description": ""})


@pytest.mark.asyncio
async def test_portraits_do_not_generate_without_confirm():
    images = _FakeImages()
    out = await generate_portraits("hero-1", count=3, confirm=False, images=images)
    assert out["confirm_required"] is True
    assert images.calls == 0


@pytest.mark.asyncio
async def test_portraits_fail_clearly_when_comfyui_is_down():
    images = _FakeImages(error=ProviderError("ComfyUI is not reachable.", status_code=502, kind="provider"))
    with pytest.raises(ProviderError) as exc:
        await generate_portraits("hero-1", count=2, confirm=True, images=images)
    assert "ComfyUI" in str(exc.value)


def test_profile_accepts_numeric_age_from_the_model():
    # Local models often return "age": 68 as a number even when asked for text.
    profile = CharacterProfile.model_validate({"name": "Thomas", "age": 68, "description": "a lighthouse keeper"})
    assert profile.age == "68"
