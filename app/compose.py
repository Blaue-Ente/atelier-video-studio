from __future__ import annotations

from pathlib import Path
from typing import Any

from app.images import file_to_data_url, normalize_image_ref
from app.schemas import ConsistencyEntity


def compose_prompt(
    user_prompt: str,
    *,
    character: ConsistencyEntity | None = None,
    style: ConsistencyEntity | None = None,
) -> str:
    parts: list[str] = []
    if character and (character.description or character.name):
        label = character.name or "character"
        body = (character.description or "").strip()
        parts.append(f"[Character: {label}] {body}".strip())
    if style and (style.description or style.name):
        label = style.name or "style"
        body = (style.description or "").strip()
        parts.append(f"[Style: {label}] {body}".strip())
    if user_prompt and user_prompt.strip():
        parts.append(user_prompt.strip())
    return "\n\n".join(parts)


def collect_reference_images(
    *,
    character: ConsistencyEntity | None = None,
    style: ConsistencyEntity | None = None,
    extra: list[str] | None = None,
) -> list[str]:
    urls: list[str] = []
    for entity in (character, style):
        if not entity:
            continue
        for path in entity.image_paths:
            try:
                urls.append(file_to_data_url(Path(path)))
            except Exception:
                continue
    for item in extra or []:
        normalized = normalize_image_ref(item)
        if normalized:
            urls.append(normalized)
    return urls


def pick_seed(*candidates: Any) -> int | None:
    for value in candidates:
        if value is None or value == "":
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


ASPECT_SIZES = {
    "1:1": (1024, 1024),
    "16:9": (1280, 720),
    "9:16": (720, 1280),
    "4:3": (1024, 768),
    "3:4": (768, 1024),
    "21:9": (1344, 576),
    "3:2": (1152, 768),
    "2:3": (768, 1152),
}


def parse_size(size: str | None) -> tuple[int | None, int | None]:
    if not size:
        return None, None
    text = str(size).lower().replace(" ", "")
    if "x" not in text:
        return None, None
    left, right = text.split("x", 1)
    try:
        return int(left), int(right)
    except ValueError:
        return None, None


def size_from_aspect(aspect_ratio: str | None) -> tuple[int | None, int | None]:
    if not aspect_ratio:
        return None, None
    return ASPECT_SIZES.get(str(aspect_ratio).strip(), (None, None))
