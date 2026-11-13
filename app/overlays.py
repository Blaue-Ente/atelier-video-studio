from __future__ import annotations

from pathlib import Path
from typing import Any

from app.paths import Paths


def bundled_font(paths: Paths | None = None) -> Path | None:
    root = (paths.root if paths else Path(__file__).resolve().parent.parent) / "assets" / "fonts"
    for name in ("AtkinsonHyperlegible-Regular.ttf", "AtkinsonHyperlegibleNext-Regular.ttf", "OFL.ttf"):
        candidate = root / name
        if candidate.is_file():
            return candidate
    matches = list(root.glob("*.ttf")) if root.is_dir() else []
    return matches[0] if matches else None


def render_overlay_png(
    overlay: dict[str, Any],
    dest: Path,
    *,
    width: int,
    height: int,
    paths: Paths | None = None,
) -> Path | None:
    if not overlay or not overlay.get("text"):
        return None
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (int(width), int(height)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font_path = bundled_font(paths)
    size = max(22, int(height * 0.032))
    try:
        font = ImageFont.truetype(str(font_path), size=size) if font_path else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()
    kind = str(overlay.get("kind") or "lower_third")
    text = str(overlay.get("text") or "").strip()
    if kind == "phone_msg":
        _phone_bubble(draw, font, text, width, height)
    elif kind in {"time_card", "day_card"}:
        _top_card(draw, font, text, width, height)
    else:
        _lower_third(draw, font, text, width, height)
    img.save(dest)
    return dest


def _text_size(draw, font, text: str) -> tuple[int, int]:
    try:
        box = draw.textbbox((0, 0), text, font=font)
        return int(box[2] - box[0]), int(box[3] - box[1])
    except Exception:
        return max(8, len(text) * 8), 16


def _phone_bubble(draw, font, text: str, width: int, height: int) -> None:
    lines = _wrap(text, 36)
    tw, th = 0, 0
    sizes = [_text_size(draw, font, line) for line in lines]
    tw = max((w for w, _ in sizes), default=80)
    th = sum(h for _, h in sizes) + 8 * max(0, len(lines) - 1)
    pad_x, pad_y = 22, 16
    box_w, box_h = tw + pad_x * 2, th + pad_y * 2
    x1 = width - box_w - int(width * 0.06)
    y1 = height - box_h - int(height * 0.12)
    x2, y2 = x1 + box_w, y1 + box_h
    draw.rounded_rectangle([x1, y1, x2, y2], radius=18, fill=(18, 22, 28, 230), outline=(120, 220, 160, 255), width=2)
    y = y1 + pad_y
    for (line, (lw, lh)) in zip(lines, sizes):
        draw.text((x1 + pad_x, y), line, font=font, fill=(220, 255, 230, 255))
        y += lh + 8


def _top_card(draw, font, text: str, width: int, height: int) -> None:
    tw, th = _text_size(draw, font, text)
    pad_x, pad_y = 18, 10
    box_w, box_h = tw + pad_x * 2, th + pad_y * 2
    x1 = (width - box_w) // 2
    y1 = int(height * 0.07)
    draw.rounded_rectangle(
        [x1, y1, x1 + box_w, y1 + box_h],
        radius=8,
        fill=(8, 10, 14, 200),
        outline=(230, 230, 230, 180),
        width=1,
    )
    draw.text((x1 + pad_x, y1 + pad_y), text, font=font, fill=(245, 245, 245, 255))


def _lower_third(draw, font, text: str, width: int, height: int) -> None:
    tw, th = _text_size(draw, font, text)
    pad_x, pad_y = 28, 14
    box_h = th + pad_y * 2
    y1 = height - box_h - int(height * 0.08)
    draw.rectangle([0, y1, width, y1 + box_h], fill=(8, 10, 16, 200))
    draw.text((int(width * 0.06), y1 + pad_y), text, font=font, fill=(240, 240, 240, 255))


def _wrap(text: str, width: int) -> list[str]:
    words = (text or "").split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        trial = current + " " + word
        if len(trial) <= width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines[:6]
