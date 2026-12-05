from __future__ import annotations

import random
from pathlib import Path
from typing import Any

from app.compose import compose_prompt
from app.character_views import DEFAULT_OUTFIT, identity_text, outfit_text
from app.errors import ProviderError, ValidationFailed
from app.images import file_to_data_url

VIEW_PROVIDER = "comfyui"
VIEW_MODEL = "flux2-klein-4b"
VIEW_ORDER: tuple[str, ...] = ("front", "three_quarter", "side", "back", "closeup")

# The angle goes first and is spelled out: klein follows the base image's pose strongly, and a soft
# "three-quarter view" or "side view" at the end of the prompt came out almost frontal (Dec 2026 live run).
_TURN = "the same character as in the reference image, shown from a different angle"
_SHOT = {
    "front": "full body front view, standing straight and facing the camera directly",
    "three_quarter": (
        f"full body three-quarter view, body and head turned 45 degrees to the left, "
        f"one shoulder clearly closer to the camera, {_TURN}"
    ),
    "side": (
        f"full body exact side profile view, body and head turned 90 degrees to the left, "
        f"only one side of the head and body visible, {_TURN}"
    ),
    "back": f"full body back view, seen from directly behind, the face is not visible, {_TURN}",
    "closeup": (
        f"close-up portrait of the head and shoulders only, the head fills most of the frame, "
        f"cropped at the upper chest, {_TURN}"
    ),
}
_BACKGROUND = "plain flat light grey studio background with nothing else in it, no scenery, no sky, no buildings, even studio light, no props, no text"


def view_prompts(identity: str, outfit_text: str) -> dict[str, str]:
    """One English prompt per view: the angle first, then the look (identity and outfit), then the background."""
    look = ", ".join(part.strip() for part in (identity, outfit_text) if part and part.strip())
    return {view: ", ".join(part for part in (shot, look, _BACKGROUND) if part) for view, shot in _SHOT.items()}


async def generate_views(
    images: Any,
    character_id: str,
    *,
    base_index: int,
    outfit: str = DEFAULT_OUTFIT,
    views: list[str] | None = None,
    seeds: int = 2,
    provider: str = VIEW_PROVIDER,
    model: str = VIEW_MODEL,
    errors: list[str] | None = None,
) -> dict[str, list[str]]:
    """Make candidate views of a character from one of its images. Free: local ComfyUI only.

    Returns gallery asset ids per view. A failed seed is skipped and described in `errors`.
    """
    views = list(views) if views else list(VIEW_ORDER)
    for view in views:
        if view not in VIEW_ORDER:
            raise ValidationFailed("Непознат изглед.")
    entity = images.consistency.get_character(character_id)
    if not 0 <= base_index < len(entity.image_paths):
        raise ValidationFailed("Няма такава снимка.")
    resolved = await images.registry.resolve_model(provider, model)
    if resolved.source != "local":
        raise ValidationFailed("Изгледите се правят само с безплатния локален модел.")
    base = file_to_data_url(Path(entity.image_paths[base_index]))
    prompts = view_prompts(identity_text(entity), outfit_text(entity, outfit))
    # The character's fixed style as TEXT only: passing style_id would add the style's photos as references.
    style_block = compose_prompt("", style=images.consistency.resolve_style_for(entity, None))
    if style_block:
        prompts = {view: f"{text}\n\n{style_block}" for view, text in prompts.items()}
    seeds = max(1, int(seeds))
    start = random.randint(0, 2**31 - 1 - 2 * seeds * len(VIEW_ORDER))
    result: dict[str, list[str]] = {}
    for i, view in enumerate(views):
        result[view] = []
        for k in range(seeds):
            payload = {
                "provider": provider,
                "model": model,
                "prompt": prompts[view],
                "n": 1,
                "size": "1024x1024",
                "seed": start + seeds * i + k,
                "input_images": [base],
            }
            try:
                generated = await images.generate(payload)
            except ProviderError as exc:
                if errors is not None:
                    errors.append(f"{view}: {exc}")
                continue
            result[view].extend(asset["id"] for asset in generated.get("assets", []))
    return result
