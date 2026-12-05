from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.character_views import identity_text, outfit_text, view_entries
from app.images import file_to_data_url
from app.schemas import ConsistencyEntity, ImageModel

# Used when a model does not declare `max_input_images`. A model entry can declare it: in a generic HTTP image
# provider YAML (config/providers/*.yaml, under the model) as `max_input_images: 1`, or in code on the ImageModel
# (ComfyUI klein declares 2). Provider values are not guessed here.
DEFAULT_MAX_INPUT_IMAGES = 4

_POSITION_PHRASES = {
    "left": "on the left of the frame",
    "center": "in the center of the frame",
    "right": "on the right of the frame",
    "foreground": "in the foreground",
    "background": "in the background",
}


@dataclass
class CastRefs:
    images: list[str] = field(default_factory=list)
    prompt: str = ""
    trimmed: bool = False
    text_only: list[str] = field(default_factory=list)


def effective_limit(model: ImageModel) -> int:
    """How many reference images one still may carry on this model."""
    if model.input_images is False:
        return 0
    if model.max_input_images is not None:
        return max(0, int(model.max_input_images))
    return DEFAULT_MAX_INPUT_IMAGES


def pick_view_image(entity: ConsistencyEntity, view: str, outfit: str) -> int | None:
    """Index of the one image that best shows `entity` in this view and outfit, or None without images."""
    entries = view_entries(entity)
    if not entries:
        return None

    def first(match) -> int | None:
        return next((e["index"] for e in entries if match(e)), None)

    for found in (
        first(lambda e: e["view"] == view and e["outfit"] == outfit),
        first(lambda e: e["view"] == "three_quarter" and e["outfit"] == outfit),
        first(lambda e: e["view"] == "front" and e["outfit"] == outfit),
        first(lambda e: e["view"] == "any" and e["outfit"] == outfit),
        first(lambda e: e["outfit"] == outfit),
    ):
        if found is not None:
            return found
    return entries[0]["index"]


def _data_url(entity: ConsistencyEntity, index: int) -> str | None:
    try:
        return file_to_data_url(Path(entity.image_paths[index]))
    except Exception:
        return None


def _description(entity: ConsistencyEntity, outfit: str) -> str:
    parts = [identity_text(entity).strip()]
    worn = outfit_text(entity, outfit).strip()
    if worn:
        parts.append(f"wearing {worn}")
    return "; ".join(p for p in parts if p)


def build_cast_references(
    entries: list[dict],
    characters: dict[str, ConsistencyEntity],
    *,
    location_image: str | None,
    limit: int,
    style_text: str = "",
    camera_image: str | None = None,
) -> CastRefs:
    """One reference image per visible character, numbered in a prompt that says who is who.

    Characters keep the order of `entries`. Over the limit the location is dropped first, then the
    last characters, who are described by text only. `camera_image` (the first still of this beat's camera)
    sits after the characters and before the location, so over the limit the location goes first and then it.
    `style_text` goes after the numbered sentences.
    """
    refs = CastRefs()
    sentences: list[str] = []
    wanted_images = 0
    seen: set[str] = set()
    for entry in entries:
        cid = str(entry.get("id"))
        entity = characters.get(cid)
        if entity is None or cid in seen:
            continue  # unknown id, or a repeat: never two images of one character
        seen.add(cid)
        outfit = str(entry.get("outfit") or "default")
        index = pick_view_image(entity, str(entry.get("view") or "any"), outfit)
        url = _data_url(entity, index) if index is not None else None
        if url is not None:
            wanted_images += 1
        description = _description(entity, outfit)
        position = _POSITION_PHRASES.get(str(entry.get("position") or ""), "")
        if url is not None and len(refs.images) < limit:
            refs.images.append(url)
            head = f"{entity.name} from image {len(refs.images)}"
        else:
            head = entity.name
            if url is not None:
                refs.trimmed = True
            refs.text_only.append(entity.id)
        sentence = f"{head} ({description})" if description else head
        sentences.append(f"{sentence} {position}".rstrip() + ".")
    if camera_image:
        if len(refs.images) < limit:
            refs.images.append(camera_image)
            sentences.append(f"Same camera as image {len(refs.images)}: keep the background, layout and light.")
        else:
            refs.trimmed = True
    if location_image:
        if len(refs.images) < limit:
            refs.images.append(location_image)
            sentences.append(f"Background and light as in image {len(refs.images)}.")
        else:
            refs.trimmed = True
    if style_text.strip():
        sentences.append(style_text.strip())
    refs.prompt = " ".join(sentences)
    return refs
