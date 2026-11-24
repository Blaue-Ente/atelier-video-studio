from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.errors import ValidationFailed
from app.llm import JsonLLM

PORTRAIT_ANGLES = [
    "front view, looking at the camera",
    "three-quarter view",
    "profile view, looking to the left",
]
PORTRAIT_MODEL = "flux2-klein-4b"
PORTRAIT_PROVIDER = "comfyui"

PROFILE_SYSTEM = (
    "Създай уникален герой за видео серия. Върни САМО JSON обект с ключове: "
    "name, age, look, outfit, temperament, distinct_marks, description. "
    "description е едно подробно изречение с външен вид, годни за промпт на изображение."
)


class CharacterProfile(BaseModel):
    # Local models often answer "age": 68 as a number; accept it as text.
    model_config = ConfigDict(coerce_numbers_to_str=True)

    name: str = Field(min_length=1)
    age: str = ""
    look: str = ""
    outfit: str = ""
    temperament: str = ""
    distinct_marks: str = ""
    description: str = Field(min_length=1)


async def generate_profile(prompt: str, *, model: str, llm: JsonLLM) -> CharacterProfile:
    parsed, _status = await llm.complete(
        model=model,
        system=PROFILE_SYSTEM,
        user=prompt or "Създай произволен уникален герой.",
        schema=CharacterProfile,
        retries=1,
    )
    if parsed is None:
        raise ValidationFailed("AI не върна валиден профил на героя. Опитай пак или смени помощния модел.")
    return parsed


async def generate_portraits(char_id: str, *, count: int, confirm: bool, images: Any) -> dict[str, Any]:
    count = max(1, min(count, len(PORTRAIT_ANGLES)))
    if not confirm:
        return {"confirm_required": True, "count": count}
    character = images.consistency.get_character(char_id)
    # Reference portraits must carry only the person, not the story scene in the description,
    # otherwise the background leaks into every later image that uses them as references.
    profile = character.profile or {}
    appearance = ", ".join(part for part in (profile.get("look"), profile.get("outfit"), profile.get("distinct_marks")) if part)
    added: list[str] = []
    for angle in PORTRAIT_ANGLES[:count]:
        result = await images.generate(
            {
                "provider": PORTRAIT_PROVIDER,
                "model": PORTRAIT_MODEL,
                "prompt": f"{appearance or character.description}, {angle}, plain neutral background, studio light",
                "n": 1,
                "size": "1024x1024",
            }
        )
        for asset in result.get("assets", []):
            data = Path(asset["path"]).read_bytes()
            data_url = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
            images.consistency.add_image("character", char_id, data_url)
            added.append(asset["id"])
    return {"generated": len(added), "asset_ids": added}
