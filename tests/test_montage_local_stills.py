"""Montage beat stills on the default local model (ComfyUI flux2-klein-4b, no negative prompt support)."""

from __future__ import annotations

import pytest

from app.errors import ValidationFailed


async def test_default_negative_prompt_is_dropped_for_models_without_one(montage_runtime):
    images = montage_runtime.image_service
    base = {"provider": "comfyui", "model": "flux2-klein-4b", "prompt": "a lighthouse at night",
            "negative_prompt": "text, watermark"}
    # Montage's built-in negative prompt is a default: a model that cannot take one simply goes without.
    request, _model, _cost = await images.prepare({**base, "negative_prompt_optional": True})
    assert request.negative_prompt is None
    # A negative prompt the person typed is still refused, so they learn it was not used.
    with pytest.raises(ValidationFailed):
        await images.prepare(base)


async def test_montage_beat_payload_marks_its_negative_prompt_optional(montage_runtime):
    from app.beats import Beat

    m = montage_runtime.montage
    project = m.save_project({"name": "Stills", "script": "# Stills\n\n## One\n\nHello.",
                              "image_provider": "comfyui", "image_model": "flux2-klein-4b"})
    payload = m._beat_image_payload(project, Beat(id="s1b1", text="Hello."))
    assert payload["negative_prompt"] and payload["negative_prompt_optional"] is True
    await montage_runtime.image_service.prepare(payload)  # no "does not support a negative prompt"
