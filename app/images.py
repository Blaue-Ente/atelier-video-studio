from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

from app.errors import ValidationFailed

MAX_IMAGE_BYTES = 12 * 1024 * 1024
_ALLOWED = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"}


def file_to_data_url(path: Path) -> str:
    if not path.is_file():
        raise ValidationFailed(f"Image file not found: {path}")
    data = path.read_bytes()
    if len(data) > MAX_IMAGE_BYTES:
        raise ValidationFailed(f"Image is larger than {MAX_IMAGE_BYTES} bytes: {path.name}")
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    if mime == "image/jpg":
        mime = "image/jpeg"
    if mime not in _ALLOWED:
        raise ValidationFailed(f"Unsupported image type '{mime}' for {path.name}")
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def normalize_image_ref(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if text.startswith("data:") or text.startswith("http://") or text.startswith("https://"):
        return text
    return file_to_data_url(Path(text).expanduser())


def openrouter_frame(image_url: str, frame_type: str) -> dict:
    return {
        "type": "image_url",
        "image_url": {"url": image_url},
        "frame_type": frame_type,
    }


def openrouter_reference(image_url: str) -> dict:
    return {
        "type": "image_url",
        "image_url": {"url": image_url},
    }
