from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.errors import AtelierError, ValidationFailed
from app.paths import Paths


class WritingFormat(BaseModel):
    """A writing style: how a popular YouTube format opens, moves and ends."""

    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    description: str = ""
    default_mode: Literal["serial", "episodic"] = "episodic"
    minutes: dict[str, float] = Field(default_factory=lambda: {"min": 1, "max": 10, "default": 5})
    pov: str = "third"
    hook: str = ""
    structure: str = ""
    pacing: str = ""
    ending: str = ""
    do: list[str] = Field(default_factory=list)
    dont: list[str] = Field(default_factory=list)


def _builtin_dir(paths: Paths) -> Path:
    return paths.root / "config" / "writing_formats"


def _user_dir(paths: Paths) -> Path:
    return paths.data_dir / "writing_formats"


def _read(folder: Path) -> dict[str, WritingFormat]:
    found: dict[str, WritingFormat] = {}
    if not folder.is_dir():
        return found
    for path in sorted(folder.glob("*.yaml")):
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            fmt = WritingFormat.model_validate(raw)
        except (OSError, yaml.YAMLError, ValidationError) as exc:
            raise ValidationFailed(f"Стилът за писане {path.name} е невалиден: {exc}") from exc
        found[fmt.id] = fmt
    return found


def list_formats(paths: Paths) -> list[WritingFormat]:
    """Built-in formats, each replaced by a user file with the same id."""
    merged = _read(_builtin_dir(paths))
    merged.update(_read(_user_dir(paths)))
    return list(merged.values())


def get_format(paths: Paths, format_id: str) -> WritingFormat:
    for fmt in list_formats(paths):
        if fmt.id == format_id:
            return fmt
    raise AtelierError(f"Стилът за писане „{format_id}“ не съществува.", code="not_found", status_code=404)
