from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

FIELD_HELP_PATH = Path(__file__).with_name("field_help.yaml")


@dataclass(frozen=True)
class FieldHelp:
    key: str
    label: str
    meaning: str
    limits: str


def load_field_help() -> dict[str, FieldHelp]:
    raw: dict[str, Any] = yaml.safe_load(FIELD_HELP_PATH.read_text(encoding="utf-8")) or {}
    return {
        key: FieldHelp(key=key, label=str(item.get("label", key)), meaning=str(item.get("meaning", "")), limits=str(item.get("limits", "")))
        for key, item in raw.items()
    }
