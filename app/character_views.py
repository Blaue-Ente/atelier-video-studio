from __future__ import annotations

import re

from app.schemas import ConsistencyEntity

VIEWS: tuple[str, ...] = ("front", "three_quarter", "side", "back", "closeup", "any")

DEFAULT_VIEW = "any"
DEFAULT_OUTFIT = "default"

def view_entries(entity: ConsistencyEntity) -> list[dict]:
    """One {index, view, outfit} per image, in index order. Untagged images are any/default."""
    tagged: dict[int, dict] = {}
    for item in entity.profile.get("views") or []:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("index"))
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(entity.image_paths):
            tagged[index] = item
    entries = []
    for index in range(len(entity.image_paths)):
        item = tagged.get(index, {})
        view = str(item.get("view") or DEFAULT_VIEW)
        entries.append(
            {
                "index": index,
                "view": view if view in VIEWS else DEFAULT_VIEW,
                "outfit": str(item.get("outfit") or DEFAULT_OUTFIT),
            }
        )
    return entries


def identity_text(entity: ConsistencyEntity) -> str:
    return str(entity.profile.get("identity") or entity.description or "")


def outfit_text(entity: ConsistencyEntity, outfit: str) -> str:
    outfits = entity.profile.get("outfits")
    if not isinstance(outfits, dict):
        return ""
    return str(outfits.get(outfit) or "")


def view_from_filename(name: str) -> str | None:
    stem = re.split(r"[\\/]", name)[-1].rsplit(".", 1)[0]
    tokens = [t for t in re.split(r"[_\-\s.]+", stem.lower()) if t]
    for i, token in enumerate(tokens):
        if token == "threequarter" or (token == "three" and tokens[i + 1 : i + 2] == ["quarter"]):
            return "three_quarter"
        if token in ("front", "side", "back"):
            return token
        if token in ("head", "closeup"):
            return "closeup"
    return None
