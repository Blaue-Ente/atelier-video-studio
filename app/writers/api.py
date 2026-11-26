"""Payloads and updates shared by the HTTP API and the CLI."""

from __future__ import annotations

from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from app.errors import AtelierError, ValidationFailed
from app.writers.checks import check_episode
from app.writers.craft import target_words
from app.writers.formats import get_format
from app.writers.models import Bible, Outline, SeriesSettings

EDITABLE = {
    "title", "idea", "mode", "format_id", "episode_count", "episode_minutes", "language",
    "cast", "extra_cast", "style_id", "aspect", "writer_tier", "writer_model", "feedback",
}


def _montage_project(rt: Any, name: str) -> str | None:
    """The Montage project an episode was sent to, if it still exists."""
    return name if rt.montage.store.path_for(name).is_file() else None


def series_payload(rt: Any, slug: str) -> dict[str, Any]:
    store = rt.series
    progress = rt.series_runner.status(slug)
    series = store.load(slug)
    series.progress = progress
    bible = store.read_bible(slug)
    outline = store.read_outline(slug)
    titles = {e.number: e.title for e in outline.episodes} if outline else {}
    episodes = []
    for number in sorted(set(titles) | set(store.episode_numbers(slug))):
        found = store.read_episode(slug, number)
        script, meta = found if found else ("", {})
        episodes.append(
            {
                "number": number,
                "title": meta.get("title") or titles.get(number, f"Episode {number}"),
                "written": found is not None,
                "words": meta.get("words"),
                "seconds": meta.get("seconds"),
                "checks": meta.get("checks") or {},
                "edited": bool(meta.get("edited")),
                "summary": meta.get("summary", ""),
                "script": script,
                "project": _montage_project(rt, f"{slug}-e{number:02d}"),
            }
        )
    return {
        "series": series.model_dump(),
        "models": rt.writers.models_for(series),
        "bible": bible.model_dump() if bible else None,
        "outline": outline.model_dump() if outline else None,
        "pilot": {**series.pilot, "script": store.read_pilot(slug), "project": _montage_project(rt, f"{slug}-pilot")},
        "episodes": episodes,
    }


TIER_NAMES = {"basic": "Базов", "good": "Добър", "frontier": "Фронтиър", "local": "Локален", "custom": "Свой модел"}


def tiers_payload(rt: Any) -> dict[str, Any]:
    """The four tiers, their models and whether each model still exists on OpenRouter."""
    current = rt.settings.current
    tiers = dict(current.writer_tiers)
    checked = rt.model_catalog.check(list(tiers.values()))
    cached = rt.model_catalog.load()
    return {
        "tiers": tiers,
        "names": TIER_NAMES,
        "default_tier": current.writer_default_tier,
        "plan_boost": current.writer_plan_boost,
        "status": {tier: checked[model] for tier, model in tiers.items()},
        "catalog": {
            "fetched_at": cached["fetched_at"] if cached else None,
            "count": len(cached["models"]) if cached else 0,
        },
    }


def create_series(rt: Any, payload: dict[str, Any]) -> SeriesSettings:
    """A model named in the payload makes the series custom; otherwise it takes a tier."""
    get_format(rt.paths, str(payload.get("format_id") or "horror-narration"))
    data = dict(payload)
    if not data.get("writer_tier"):
        own = str(data.get("writer_model") or "").strip()
        data["writer_tier"] = "custom" if own else rt.settings.current.writer_default_tier
    return rt.series.create(data, default_model="")


def apply_model_choice(changes: dict[str, Any]) -> dict[str, Any]:
    """Setting a model without a tier means "use exactly this model"."""
    if changes.get("writer_model") and "writer_tier" not in changes:
        changes = {**changes, "writer_tier": "custom"}
    return changes


def _parse_stage(value: Any, model: type[BaseModel], label: str) -> BaseModel:
    data = value
    if isinstance(value, str):
        try:
            data = yaml.safe_load(value)
        except yaml.YAMLError as exc:
            raise ValidationFailed(f"Невалиден YAML в {label}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationFailed(f"{label} трябва да е обект (YAML или JSON).")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ValidationFailed(f"Невалидна {label}: {exc}") from exc


def update_series(rt: Any, slug: str, payload: dict[str, Any]) -> None:
    store = rt.series
    series = store.load(slug)
    changes = apply_model_choice({k: v for k, v in payload.items() if k in EDITABLE})
    if changes.get("writer_tier") == "custom" and not (changes.get("writer_model") or series.writer_model).strip():
        raise ValidationFailed("За „Свой модел“ въведи модел.")
    if "format_id" in changes:
        get_format(rt.paths, str(changes["format_id"]))
    if changes:
        try:
            series = SeriesSettings.model_validate({**series.model_dump(), **changes})
        except ValidationError as exc:
            raise ValidationFailed(f"Невалидни настройки на серията: {exc}") from exc
        store.save(series)
    if payload.get("bible") is not None:
        store.write_bible(slug, _parse_stage(payload["bible"], Bible, "библията"))
    if payload.get("outline") is not None:
        store.write_outline(slug, _parse_stage(payload["outline"], Outline, "плана"))


def save_episode(rt: Any, slug: str, number: int, script: str) -> None:
    store = rt.series
    series = store.load(slug)
    if not script.strip():
        raise ValidationFailed("Сценарият на епизода е празен.")
    found = store.read_episode(slug, number)
    meta = dict(found[1]) if found else {}
    outline = store.read_outline(slug)
    ending = next((e.ending for e in outline.episodes if e.number == number), "") if outline else ""
    checks = check_episode(
        script, target=target_words(series.episode_minutes), serial=series.mode == "serial", ending=ending
    )
    meta.update({"words": checks["words"], "seconds": checks["seconds"], "checks": checks, "edited": True})
    store.write_episode(slug, number, script, meta)


def save_pilot(rt: Any, slug: str, script: str) -> None:
    rt.series.load(slug)
    if not script.strip():
        raise ValidationFailed("Пилотът е празен.")
    rt.series.write_pilot(slug, script)


def review_pilot(rt: Any, slug: str, approved: bool, notes: str) -> SeriesSettings:
    store = rt.series
    series = store.load(slug)
    notes = (notes or "").strip()
    series.pilot = {**series.pilot, "status": "approved" if approved else "rejected", "notes": notes}
    if not approved and notes and notes not in series.feedback:
        series.feedback.append(notes)
    return store.save(series)


def delete_series(rt: Any, slug: str) -> None:
    rt.series.load(slug)
    if rt.series_runner.is_busy(slug):
        raise AtelierError("Серията се пише в момента. Изчакай да свърши.", code="busy", status_code=409)
    rt.series.delete(slug)
