from __future__ import annotations

import re
from typing import Any

from app.schemas import CostEstimate, GenerateRequest, ImageGenerateRequest, ImageModel, VideoModel

_TOKEN_RE = re.compile(r"token", re.I)
_CENTS_RE = re.compile(r"cent", re.I)
_SECOND_RE = re.compile(
    r"(per[_-]?video[_-]?second|per[_-]?second|output[_-]?second|duration[_-]?seconds?|seconds?)",
    re.I,
)
_RES_TOKEN_RE = re.compile(
    r"(360p|480p|540p|720p|768p|1080p|1440p|2160p|1k|2k|4k)",
    re.I,
)

_RES_ALIASES = {
    "360p": {"360p", "360"},
    "480p": {"480p", "480", "sd"},
    "540p": {"540p", "540"},
    "720p": {"720p", "720", "hd"},
    "768p": {"768p", "768"},
    "1080p": {"1080p", "1080", "fhd", "fullhd"},
    "1k": {"1k", "1K"},
    "2k": {"2k", "2K", "1440p"},
    "4k": {"4k", "4K", "2160p", "uhd"},
}


def estimate_cost(model: VideoModel, request: GenerateRequest) -> CostEstimate:
    skus = model.pricing_skus or {}
    if not skus:
        return CostEstimate(
            known=False,
            amount_usd=None,
            reason="This model has no pricing_skus, so the cost cannot be estimated.",
        )

    classified = [_classify_sku(name, value) for name, value in skus.items()]
    estimable = [item for item in classified if item["estimable"]]
    token_names = [item["name"] for item in classified if item["kind"] == "token"]

    if not estimable:
        names = ", ".join(token_names or [item["name"] for item in classified])
        return CostEstimate(
            known=False,
            amount_usd=None,
            reason=(
                f"Cannot estimate from SKU type(s): {names}. "
                "Token-based SKUs need usage that is only known after the job finishes."
            ),
        )

    chosen = _pick_sku(estimable, request.resolution)
    if chosen["kind"] == "per_second" and request.duration in (None, -1):
        return CostEstimate(
            known=False,
            amount_usd=None,
            sku_used=chosen["name"],
            reason="This SKU is priced per second, but no duration was provided.",
        )

    amount = chosen["unit_usd"]
    components = [
        {
            "sku": chosen["name"],
            "unit_usd": chosen["unit_usd"],
            "kind": chosen["kind"],
        }
    ]
    if chosen["kind"] == "per_second":
        amount = chosen["unit_usd"] * float(request.duration)

    audio_sku = _pick_audio_sku(estimable) if request.generate_audio else None
    if audio_sku and audio_sku["name"] != chosen["name"]:
        extra = audio_sku["unit_usd"]
        if audio_sku["kind"] == "per_second" and request.duration not in (None, -1):
            extra *= float(request.duration)
        amount += extra
        components.append(
            {"sku": audio_sku["name"], "unit_usd": extra, "kind": audio_sku["kind"]}
        )

    return CostEstimate(
        known=True,
        amount_usd=round(amount, 6),
        sku_used=chosen["name"],
        components=components,
    )


def _classify_sku(name: str, value: Any) -> dict[str, Any]:
    numeric = _to_float(value)
    kind = "flat"
    estimable = numeric is not None
    if _TOKEN_RE.search(name):
        kind = "token"
        estimable = False
    elif numeric is None:
        estimable = False
        kind = "unknown"
    elif _SECOND_RE.search(name):
        kind = "per_second"
    unit = numeric
    if unit is not None and _CENTS_RE.search(name):
        unit = unit / 100.0
    return {
        "name": name,
        "kind": kind,
        "estimable": estimable and unit is not None,
        "unit_usd": unit,
        "resolution": _sku_resolution(name),
    }


def _pick_sku(skus: list[dict[str, Any]], resolution: str | None) -> dict[str, Any]:
    wanted = _normalize_resolution(resolution)
    if wanted:
        matched = [s for s in skus if s["resolution"] and s["resolution"] == wanted]
        if matched:
            return _prefer_per_second(matched)
        # SKU names sometimes carry 720p while the UI selected 1280x720 — already normalized.
    generic = [s for s in skus if not s["resolution"]]
    pool = generic or skus
    return _prefer_per_second(pool)


def _prefer_per_second(skus: list[dict[str, Any]]) -> dict[str, Any]:
    per_second = [s for s in skus if s["kind"] == "per_second"]
    return (per_second or skus)[0]


def _pick_audio_sku(skus: list[dict[str, Any]]) -> dict[str, Any] | None:
    audio = [s for s in skus if "audio" in s["name"].lower()]
    return audio[0] if audio else None


def _sku_resolution(name: str) -> str | None:
    match = _RES_TOKEN_RE.search(name.replace(" ", "").replace("_", ""))
    if not match:
        match = _RES_TOKEN_RE.search(name)
    if not match:
        return None
    return _normalize_resolution(match.group(1))


def _normalize_resolution(value: str | None) -> str | None:
    if not value:
        return None
    token = value.strip().lower()
    for canonical, aliases in _RES_ALIASES.items():
        if token in {a.lower() for a in aliases} or token == canonical:
            return canonical
    return token


# OpenRouter bills a generated image as output tokens. Measured in Nov 2026 on 16:9 / 9:16 stills,
# Seedream 5.0 Flash and Flux-3 Klein billed ~4096 tokens per image (one per 16x16 patch of ~1 MP),
# 2.3x the 1670 once assumed. Gemini images are about 1290 tokens; 1670 keeps a margin for those.
IMAGE_OUTPUT_TOKENS = 4096
GEMINI_IMAGE_OUTPUT_TOKENS = 1670


def _image_output_tokens(model: ImageModel) -> int:
    model_id = (model.id or "").lower()
    return GEMINI_IMAGE_OUTPUT_TOKENS if model_id.startswith("google/") or "gemini" in model_id else IMAGE_OUTPUT_TOKENS


def estimate_image_cost(model: ImageModel, request: ImageGenerateRequest) -> CostEstimate:
    n = max(1, int(request.n or 1))
    if model.provider == "openrouter" and model.id.endswith(":free"):
        return CostEstimate(known=True, amount_usd=0.0, sku_used="free",
                            reason="OpenRouter free variant (rate-limited).")
    extra = model.extra or {}
    pricing = extra.get("pricing")
    if isinstance(pricing, dict):
        # OpenRouter prices most image models per output token ("image_output"); "image" there is the price
        # of an *input* image and is often "0". A zero is no estimate: it would let paid images pass as free.
        per_token = _to_float(pricing.get("image_output"))
        if per_token:
            tokens = _image_output_tokens(model)
            unit = per_token * tokens
            return CostEstimate(
                known=True,
                amount_usd=round(unit * n, 6),
                sku_used="pricing.image_output",
                reason=f"About {tokens} output tokens per image; the bill may differ a little.",
                components=[{"sku": "pricing.image_output", "unit_usd": round(unit, 6), "count": n}],
            )
        unit = _to_float(pricing.get("output_image") or pricing.get("image"))
        if unit:
            return CostEstimate(
                known=True,
                amount_usd=round(unit * n, 6),
                sku_used="pricing.image",
                components=[{"sku": "pricing.image", "unit_usd": unit, "count": n}],
            )
    if isinstance(pricing, list):
        image_lines = [
            item
            for item in pricing
            if isinstance(item, dict)
            and str(item.get("billable") or item.get("unit") or "").lower() in {
                "output_image",
                "image",
                "images",
            }
        ]
        chosen = None
        wanted = (request.resolution or request.size or "").lower()
        for item in image_lines:
            variant = str(item.get("variant") or item.get("resolution") or "").lower()
            if wanted and variant and wanted in variant:
                chosen = item
                break
        chosen = chosen or (image_lines[0] if image_lines else None)
        if chosen:
            unit = _to_float(chosen.get("cost_usd") or chosen.get("usd") or chosen.get("price"))
            if unit is not None:
                return CostEstimate(
                    known=True,
                    amount_usd=round(unit * n, 6),
                    sku_used=str(chosen.get("billable") or "output_image"),
                    components=[{"sku": chosen.get("billable"), "unit_usd": unit, "count": n}],
                )
    if model.pricing_skus:
        fake_video = VideoModel(
            id=model.id,
            name=model.name,
            provider=model.provider,
            pricing_skus=model.pricing_skus,
            extra=model.extra,
        )
        video_req = GenerateRequest(
            provider=request.provider,
            model=request.model,
            prompt=request.prompt,
            resolution=request.resolution,
            size=request.size,
            seed=request.seed,
        )
        estimate = estimate_cost(fake_video, video_req)
        if estimate.known and estimate.amount_usd is not None:
            estimate.amount_usd = round(estimate.amount_usd * n, 6)
            estimate.components = list(estimate.components) + [{"sku": "n", "count": n}]
            return estimate
        if not estimate.known:
            return estimate
    return CostEstimate(
        known=False,
        amount_usd=None,
        reason="This image model has no estimable price (no pricing.image / pricing_skus).",
    )


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace("$", "").replace(",", "")
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    if isinstance(value, dict):
        for key in ("usd", "amount", "price", "cents"):
            if key in value:
                parsed = _to_float(value[key])
                if parsed is not None:
                    if key == "cents":
                        return parsed / 100.0
                    return parsed
    return None
