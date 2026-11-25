"""Still prompts found in the cloud/local render tests (Nov 2026)."""

from __future__ import annotations

from app.beats import Beat, _safe_prompt
from app.storyboard import NEGATIVE_STILL, SYSTEM


def test_fallback_prompt_drops_dialogue_and_style_words():
    beat = Beat(id="b1", text='“Plain shoyu,” he said, eyes on the clock.', shot_type="close")
    prompt = _safe_prompt(beat)
    # Quoted words get painted onto signs and screens; "stylized" turned a photoreal drama into anime.
    assert "Plain shoyu" not in prompt and "stylized" not in prompt
    assert "eyes on the clock" in prompt


def test_defaults_do_not_push_a_look():
    # The look comes from the project style; the storyboard and negatives must not override it.
    assert "photoreal" not in NEGATIVE_STILL
    assert "stylized" not in SYSTEM.lower()


async def test_locked_hero_is_drawn_only_in_beats_that_show_them(montage_runtime):
    m = montage_runtime.montage
    m.images.consistency.save_character({"id": "lena-marek", "name": "Lena Marek", "description": "chef"})
    project = m.save_project({"name": "Hero", "script": "# H\n\n## One\n\nHi.",
                              "image_provider": "comfyui", "image_model": "flux2-klein-4b"})
    project.character_id = "lena-marek"
    payload = m._beat_image_payload
    assert payload(project, Beat(id="a", text="x", subject=["lena-marek"]))["character_id"] == "lena-marek"
    assert payload(project, Beat(id="b", text="x", subject=["Lena"]))["character_id"] == "lena-marek"
    # Someone else on screen: Tessa must not get Lena's face.
    assert payload(project, Beat(id="c", text="Tessa in a yellow raincoat.", subject=["Tessa"]))["character_id"] is None
    assert payload(project, Beat(id="d", text="The rain.", subject=[]))["character_id"] is None


async def test_unsupported_negative_is_written_into_cloud_prompts(montage_runtime):
    images = montage_runtime.image_service
    base = {"prompt": "a lighthouse at night", "negative_prompt": "text, watermark", "negative_prompt_optional": True}
    local, _m, _c = await images.prepare({**base, "provider": "comfyui", "model": "flux2-klein-4b"})
    assert local.prompt == "a lighthouse at night" and local.negative_prompt is None
    # A cloud model without a negative field (like every OpenRouter image model).
    images.registry.get("fake-image").model.negative_prompt = False
    cloud, _m, _c = await images.prepare({**base, "provider": "fake-image", "model": "fake/image"})
    assert cloud.negative_prompt is None and cloud.prompt.endswith("Avoid: text, watermark.")
