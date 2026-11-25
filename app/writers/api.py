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
    "cast", "extra_cast", "style_id", "aspect", "writer_model", "feedback",
}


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
            }
        )
    return {
        "series": series.model_dump(),
        "bible": bible.model_dump() if bible else None,
        "outline": outline.model_dump() if outline else None,
        "pilot": {**series.pilot, "script": store.read_pilot(slug)},
        "episodes": episodes,
    }


def create_series(rt: Any, payload: dict[str, Any]) -> SeriesSettings:
    get_format(rt.paths, str(payload.get("format_id") or "horror-narration"))
    return rt.series.create(payload, default_model=rt.settings.current.writer_model)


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
    changes = {k: v for k, v in payload.items() if k in EDITABLE}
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
    if rt.series_runner.is_running(slug):
        raise AtelierError("Серията се пише в момента. Изчакай да свърши.", code="busy", status_code=409)
    rt.series.delete(slug)
