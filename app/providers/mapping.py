from __future__ import annotations

import re
from typing import Any

_VAR = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")


def get_path(data: Any, path: str | None, default: Any = None) -> Any:
    if not path:
        return data if path == "" else default
    current = data
    for part in str(path).split("."):
        if current is None:
            return default
        if part.isdigit():
            index = int(part)
            if isinstance(current, list) and 0 <= index < len(current):
                current = current[index]
            else:
                return default
        elif isinstance(current, dict):
            if part in current:
                current = current[part]
            else:
                return default
        else:
            return default
    return current


def interpolate(template: Any, ctx: dict[str, Any]) -> Any:
    if template is None:
        return None
    if isinstance(template, str):
        if template.startswith("$"):
            return ctx.get(template[1:])
        def repl(match: re.Match[str]) -> str:
            value = ctx.get(match.group(1))
            return "" if value is None else str(value)
        return _VAR.sub(repl, template)
    if isinstance(template, list):
        return [interpolate(item, ctx) for item in template]
    if isinstance(template, dict):
        # `$when: first_frame` keeps this object only when that variable is set
        # (e.g. an image item that must vanish for plain text-to-video).
        if "$when" in template:
            if not ctx.get(str(template["$when"])):
                return None
            template = {key: value for key, value in template.items() if key != "$when"}
        return {key: interpolate(value, ctx) for key, value in template.items()}
    return template


def omit_empty(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            item = omit_empty(item)
            if item is None or item == "" or item == [] or item == {}:
                continue
            cleaned[key] = item
        return cleaned
    if isinstance(value, list):
        return [omit_empty(item) for item in value if omit_empty(item) not in (None, "", [], {})]
    return value


def map_status(raw: Any, status_map: dict[str, str] | None) -> str:
    if raw is None:
        return "pending"
    text = str(raw)
    if not status_map:
        return text
    return status_map.get(text, status_map.get(text.lower(), text))


def request_context(request: Any, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    ctx = {
        "provider": getattr(request, "provider", None),
        "model": getattr(request, "model", None),
        "prompt": getattr(request, "prompt", None),
        "duration": getattr(request, "duration", None),
        "resolution": getattr(request, "resolution", None),
        "aspect_ratio": getattr(request, "aspect_ratio", None),
        "size": getattr(request, "size", None),
        "generate_audio": getattr(request, "generate_audio", None),
        "seed": getattr(request, "seed", None),
        "first_frame": getattr(request, "first_frame", None),
        "last_frame": getattr(request, "last_frame", None),
        "style_references": getattr(request, "style_references", None),
        "provider_options": getattr(request, "provider_options", None),
        "negative_prompt": getattr(request, "negative_prompt", None),
        "n": getattr(request, "n", None),
        "width": getattr(request, "width", None),
        "height": getattr(request, "height", None),
        "input_images": getattr(request, "input_images", None),
        "first_image": (getattr(request, "input_images", None) or [None])[0],
    }
    if extra:
        ctx.update(extra)
    return ctx
