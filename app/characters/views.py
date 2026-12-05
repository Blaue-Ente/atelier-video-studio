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

_SHOT = {
    "front": "full body, standing, front view, facing the camera",
    "three_quarter": "full body, standing, three-quarter view",
    "side": "full body, standing, side view, profile",
    "back": "full body, standing, back view, seen from behind",
    "closeup": "head and shoulders close-up, facing the camera",
}
_BACKGROUND = "plain light grey background, even studio light, no props, no text"


def view_prompts(identity: str, outfit_text: str) -> dict[str, str]:
    """One English prompt per view; the look comes from the identity (and outfit) text only."""
    look = ", ".join(part.strip() for part in (identity, outfit_text) if part and part.strip())
    return {view: ", ".join(part for part in (look, shot, _BACKGROUND) if part) for view, shot in _SHOT.items()}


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
