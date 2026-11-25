from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from app.errors import AtelierError, ValidationFailed
from app.paths import Paths
from app.writers.models import Bible, Outline, SeriesSettings

_BG = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s",
    "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sht", "ъ": "a",
    "ь": "y", "ю": "yu", "я": "ya", "ё": "yo", "э": "e", "ы": "y",
}
_SLUG_OK = re.compile(r"^[a-z0-9][a-z0-9_-]{0,80}$")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _base_slug(title: str) -> str:
    text = "".join(_BG.get(ch, ch) for ch in (title or "").lower())
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:60].strip("-")


def series_slug(title: str, taken: set[str]) -> str:
    """A unique latin slug from any title (Cyrillic is transliterated)."""
    base = _base_slug(title)
    if not base:
        number = 1
        while f"series-{number}" in taken:
            number += 1
        return f"series-{number}"
    candidate, number = base, 2
    while candidate in taken:
        suffix = f"-{number}"
        candidate = base[: 60 - len(suffix)].strip("-") + suffix
        number += 1
    return candidate


def check_slug(slug: str) -> str:
    if not _SLUG_OK.match(slug or ""):
        raise ValidationFailed("Невалидно име на серия.")
    return slug


class SeriesStore:
    """Each series is a folder: series.json, bible.json, outline.json, pilot.md, episodes/eNN.md|json."""

    def __init__(self, paths: Paths) -> None:
        self.paths = paths

    @property
    def root(self) -> Path:
        return self.paths.data_dir / "series"

    def folder(self, slug: str) -> Path:
        return self.root / check_slug(slug)

    def _settings_path(self, slug: str) -> Path:
        return self.folder(slug) / "series.json"

    def exists(self, slug: str) -> bool:
        return self._settings_path(slug).is_file()

    def create(self, payload: dict[str, Any], *, default_model: str) -> SeriesSettings:
        self.root.mkdir(parents=True, exist_ok=True)
        taken = {p.name for p in self.root.iterdir() if p.is_dir()}
        title = str(payload.get("title") or "").strip()
        if not title:
            raise ValidationFailed("Сериалът трябва да има заглавие.")
        data = {k: v for k, v in payload.items() if k not in {"slug", "progress", "pilot", "created_at", "updated_at"}}
        data["slug"] = series_slug(title, taken)
        data["title"] = title
        data["writer_model"] = str(payload.get("writer_model") or "").strip() or default_model
        try:
            series = SeriesSettings.model_validate(data)
        except ValidationError as exc:
            raise ValidationFailed(f"Невалидни настройки на серията: {exc}") from exc
        self.folder(series.slug).mkdir(parents=True, exist_ok=True)
        return self.save(series)

    def list(self) -> list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        items = []
        for folder in sorted(self.root.iterdir()):
            if not (folder / "series.json").is_file():
                continue
            try:
                s = self.load(folder.name)
            except AtelierError:
                continue
            items.append(
                {
                    "slug": s.slug,
                    "title": s.title,
                    "mode": s.mode,
                    "format_id": s.format_id,
                    "episode_count": s.episode_count,
                    "episode_minutes": s.episode_minutes,
                    "progress": s.progress,
                    "pilot": s.pilot,
                    "updated_at": s.updated_at,
                }
            )
        items.sort(key=lambda item: item["updated_at"], reverse=True)
        return items

    def load(self, slug: str) -> SeriesSettings:
        path = self._settings_path(slug)
        if not path.is_file():
            raise AtelierError(f"Серията „{slug}“ не съществува.", code="not_found", status_code=404)
        try:
            return SeriesSettings.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, ValidationError) as exc:
            raise ValidationFailed(f"Файлът на серията не се чете: {exc}") from exc

    def save(self, series: SeriesSettings) -> SeriesSettings:
        series.updated_at = _now()
        series.created_at = series.created_at or series.updated_at
        self._write_json(self._settings_path(series.slug), series.model_dump())
        return series

    def delete(self, slug: str) -> None:
        folder = self.folder(slug)
        if folder.is_dir():
            shutil.rmtree(folder)

    # --- stages ---

    def read_bible(self, slug: str) -> Bible | None:
        return self._read_model(self.folder(slug) / "bible.json", Bible)

    def write_bible(self, slug: str, bible: Bible) -> None:
        self._write_json(self.folder(slug) / "bible.json", bible.model_dump())

    def read_outline(self, slug: str) -> Outline | None:
        return self._read_model(self.folder(slug) / "outline.json", Outline)

    def write_outline(self, slug: str, outline: Outline) -> None:
        self._write_json(self.folder(slug) / "outline.json", outline.model_dump())

    def read_pilot(self, slug: str) -> str:
        path = self.folder(slug) / "pilot.md"
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def write_pilot(self, slug: str, markdown: str) -> None:
        path = self.folder(slug) / "pilot.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown, encoding="utf-8")

    def _episode_path(self, slug: str, number: int, suffix: str) -> Path:
        return self.folder(slug) / "episodes" / f"e{int(number):02d}{suffix}"

    def read_episode(self, slug: str, number: int) -> tuple[str, dict[str, Any]] | None:
        md = self._episode_path(slug, number, ".md")
        if not md.is_file():
            return None
        meta_path = self._episode_path(slug, number, ".json")
        meta: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                meta = {}
        return md.read_text(encoding="utf-8"), meta

    def write_episode(self, slug: str, number: int, markdown: str, meta: dict[str, Any]) -> None:
        md = self._episode_path(slug, number, ".md")
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text(markdown, encoding="utf-8")
        self._write_json(self._episode_path(slug, number, ".json"), meta)

    def delete_episode(self, slug: str, number: int) -> None:
        for suffix in (".md", ".json"):
            path = self._episode_path(slug, number, suffix)
            if path.is_file():
                path.unlink()

    def episode_numbers(self, slug: str) -> list[int]:
        folder = self.folder(slug) / "episodes"
        if not folder.is_dir():
            return []
        numbers = []
        for path in folder.glob("e*.md"):
            try:
                numbers.append(int(path.stem[1:]))
            except ValueError:
                continue
        return sorted(numbers)

    # --- helpers ---

    @staticmethod
    def _write_json(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _read_model(path: Path, model: type[BaseModel]):
        if not path.is_file():
            return None
        try:
            return model.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, ValidationError) as exc:
            raise ValidationFailed(f"{path.name} не се чете: {exc}") from exc
