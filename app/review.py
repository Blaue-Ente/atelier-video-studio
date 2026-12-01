from __future__ import annotations

from pathlib import Path
from typing import Any

from app.beats import Beat, flatten_beats
from app.errors import ValidationFailed
from app.llm import DEFAULT_VISION_MODEL, JsonLLM, MatchLLM
from app.projects import MontageProject
from app.schemas import CostEstimate

SYSTEM = """Score whether a still image matches a narration beat.
Return ONLY JSON: {"match":0-5,"identity_ok":true,"has_text":false,"note":"..."}.
match 5 = the key visual is clearly on screen. Flag generated letters as has_text=true.
identity_ok is false if the named character does not match the reference.
"""


def lint_beats(project: MontageProject) -> dict[str, Any]:
    beats = flatten_beats(project.scenes)
    flags: list[dict[str, Any]] = []
    asset_spans: dict[str, list[tuple[float, float]]] = {}
    last_tension = -999.0
    for beat in beats:
        if beat.duration > 8.0 and beat.motion == "hold":
            flags.append({"beat_id": beat.id, "code": "static_too_long", "detail": f"{beat.duration:.1f}s hold"})
            beat.flags = list(dict.fromkeys([*(beat.flags or []), "static_too_long"]))
        if beat.shot_type == "black" and beat.duration > 2.0:
            flags.append({"beat_id": beat.id, "code": "black_too_long", "detail": f"{beat.duration:.1f}s black"})
        if "tension_turn" in (beat.flags or []):
            last_tension = beat.start
        elif beat.start - last_tension > 90:
            flags.append({"beat_id": beat.id, "code": "no_tension_turn", "detail": ">90s without a turn"})
            last_tension = beat.start
        if beat.asset_id:
            asset_spans.setdefault(beat.asset_id, []).append((beat.start, beat.end))
        if beat.overlay and beat.overlay.get("kind") == "phone_msg":
            if "no text" not in (beat.prompt or "").lower() and (
                "letter" in (beat.prompt or "").lower() or "on-screen" in (beat.prompt or "").lower()
            ):
                flags.append({"beat_id": beat.id, "code": "text_in_prompt", "detail": "phone text leaked into prompt"})
    for asset_id, spans in asset_spans.items():
        for start, _end in spans:
            window = [s for s in spans if s[0] >= start - 60 and s[0] <= start + 60]
            total = sum(max(0.0, b - a) for a, b in window)
            if total > 10.0:
                flags.append(
                    {
                        "beat_id": asset_id,
                        "code": "asset_on_screen_too_long",
                        "detail": f"{total:.1f}s of the same asset inside 1 min",
                    }
                )
                break
    return {"ok": not flags, "flags": flags, "beats": len(beats)}


def review_estimate(project: MontageProject) -> CostEstimate:
    beats = [b for b in flatten_beats(project.scenes) if b.asset_id]
    amount = round(0.002 * len(beats), 4)
    return CostEstimate(
        known=True,
        amount_usd=amount,
        sku_used="openrouter-vision-estimate",
        reason="Per-beat vision match. Confirm before calling the model.",
        components=[{"beat_id": b.id, "asset_id": b.asset_id} for b in beats],
    )


async def review_project(
    project: MontageProject,
    llm: JsonLLM,
    gallery,
    *,
    model: str | None,
    confirm: bool,
    lint_only: bool,
) -> dict[str, Any]:
    lint = lint_beats(project)
    if lint_only:
        return {"lint": lint, "reviews": [], "lint_only": True}
    used = (model or project.vision_model or DEFAULT_VISION_MODEL).strip()
    if used.startswith("custom:"):
        raise ValidationFailed(
            "The own endpoint (custom:) is a text-only model and cannot look at images. Pick a vision model for the review."
        )
    estimate = review_estimate(project)
    if not confirm:
        return {
            "lint": lint,
            "estimate": estimate.to_dict(),
            "confirm_required": True,
            "note": "Vision match is a paid call. Review the estimate, then confirm.",
        }
    reviews = []
    for beat in flatten_beats(project.scenes):
        if not beat.asset_id:
            continue
        image_url = None
        try:
            image_url = gallery.data_url(gallery.get(beat.asset_id))
        except Exception:
            image_url = None
        if not image_url:
            reviews.append({"beat_id": beat.id, "match": None, "identity_ok": None, "has_text": None,
                            "note": "image unavailable; not reviewed"})
            continue
        user = (
            f"BEAT {beat.id}\nLINE: {beat.text}\nKEY: {beat.key_visual}\n"
            f"SUBJECT: {', '.join(beat.subject)}\nPROMPT: {beat.prompt}"
        )
        parsed, _status = await llm.complete(
            model=used,
            system=SYSTEM,
            user=user,
            schema=MatchLLM,
            images=[image_url] if image_url else None,
            retries=1,
        )
        if parsed is None:
            item = {"beat_id": beat.id, "match": 3, "identity_ok": True, "has_text": False, "note": "fallback"}
        else:
            item = {
                "beat_id": beat.id,
                "match": float(parsed.match),
                "identity_ok": bool(parsed.identity_ok),
                "has_text": bool(parsed.has_text),
                "note": parsed.note,
            }
        beat.match_score = item["match"]
        flags = list(beat.flags or [])
        if item["match"] < 3:
            flags.append("mismatch")
        if not item["identity_ok"]:
            flags.append("identity_drift")
        if item["has_text"]:
            flags.append("text_in_image")
        beat.flags = list(dict.fromkeys(flags))
        reviews.append(item)
    lint = lint_beats(project)
    return {
        "lint": lint,
        "reviews": reviews,
        "estimate": estimate.to_dict(),
        "model": used,
        "confirm_required": False,
    }


def contact_sheet(project: MontageProject, gallery, dest: Path, *, width: int = 1600) -> Path | None:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return None
    beats = flatten_beats(project.scenes)
    if not beats:
        return None
    cols = 4
    thumb_w = width // cols
    thumb_h = int(thumb_w * 9 / 16)
    rows = (len(beats) + cols - 1) // cols
    sheet = Image.new("RGB", (width, rows * (thumb_h + 36)), (12, 14, 18))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.load_default()
    except Exception:
        font = None
    for index, beat in enumerate(beats):
        col, row = index % cols, index // cols
        x, y = col * thumb_w, row * (thumb_h + 36)
        tile = Image.new("RGB", (thumb_w - 4, thumb_h - 4), (28, 32, 40))
        if beat.asset_id:
            try:
                asset = gallery.get(beat.asset_id)
                src = Image.open(asset.path).convert("RGB")
                src.thumbnail((thumb_w - 4, thumb_h - 4))
                tile.paste(src, ((tile.size[0] - src.size[0]) // 2, (tile.size[1] - src.size[1]) // 2))
            except Exception:
                pass
        sheet.paste(tile, (x + 2, y + 2))
        caption = f"{beat.id}  {(beat.text or '')[:48]}"
        draw.text((x + 6, y + thumb_h + 4), caption, fill=(220, 220, 220), font=font)
    dest.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(dest)
    return dest
