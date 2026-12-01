from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from app.paths import Paths

WRITER_TIERS = ("basic", "good", "frontier", "local")
# Checked against openrouter.ai/api/v1/models on 2026-11-25. "Обнови каталога" in Settings
# shows when one of them disappears.
# The previous built-in local default. A stored value equal to it was never chosen by the user,
# so it follows ATELIER_LOCAL_LLM (written by onboarding for the model it installed).
LEGACY_LOCAL_MODEL = "ollama:qwen2.5:7b"


def default_local_model() -> str:
    import os

    return (os.environ.get("ATELIER_LOCAL_LLM") or "").strip() or LEGACY_LOCAL_MODEL


DEFAULT_WRITER_TIERS = {
    "basic": "openai/gpt-6-luna",
    "good": "anthropic/claude-sonnet-5.5",
    "frontier": "anthropic/claude-opus-5.5",
    "local": LEGACY_LOCAL_MODEL,
}


def normalize_tiers(value: object) -> dict:
    """Every tier present, each a non-empty model id; unknown keys dropped."""
    given = value if isinstance(value, dict) else {}
    tiers = {
        tier: (str(given.get(tier) or "").strip() or DEFAULT_WRITER_TIERS[tier]) for tier in WRITER_TIERS
    }
    if tiers["local"] == LEGACY_LOCAL_MODEL:
        tiers["local"] = default_local_model()
    return tiers


@dataclass
class AppSettings:
    output_dir: str = ""
    publish_dir: str = ""  # empty = Videos\Atelier in the user's home
    default_provider: str = "openrouter"
    default_model: str = ""
    default_image_provider: str = "comfyui"
    default_image_model: str = "flux2-klein-4b"
    ai_assist_enabled: bool = False
    assist_model: str = field(default_factory=default_local_model)
    # Writers room: a series picks a tier; the tier's model is looked up at run time, so
    # changing a tier here moves every series on it to the new model.
    writer_tiers: dict = field(default_factory=lambda: normalize_tiers({}))
    writer_default_tier: str = "good"
    writer_plan_boost: bool = True  # bible and outline run one tier up (few tokens, most story)
    per_job_spend_cap_usd: float | None = None
    daily_spend_cap_usd: float | None = None
    poll_interval_seconds: float = 10.0
    poll_max_interval_seconds: float = 30.0
    job_timeout_seconds: float = 45 * 60
    download_auth: bool = True
    block_unknown_cost_when_capped: bool = True

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> AppSettings:
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        values = {k: v for k, v in data.items() if k in known}
        values["writer_tiers"] = normalize_tiers(values.get("writer_tiers"))
        if values.get("assist_model") == LEGACY_LOCAL_MODEL:
            values["assist_model"] = default_local_model()
        if values.get("writer_default_tier") not in WRITER_TIERS:
            values.pop("writer_default_tier", None)
        return cls(**values)


class SettingsStore:
    def __init__(self, paths: Paths) -> None:
        self.paths = paths
        self._settings = AppSettings(output_dir=str(paths.output_dir))
        self.load()

    @property
    def current(self) -> AppSettings:
        return self._settings

    def load(self) -> AppSettings:
        path = self.paths.settings_path
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    if not raw.get("output_dir"):
                        raw["output_dir"] = str(self.paths.output_dir)
                    self._settings = AppSettings.from_dict(raw)
            except (OSError, json.JSONDecodeError, TypeError):
                pass
        return self._settings

    def update(self, patch: dict) -> AppSettings:
        merged = self._settings.to_dict()
        for key, value in patch.items():
            if key in merged:
                merged[key] = value
        self._settings = AppSettings.from_dict(merged)
        self.save()
        return self._settings

    def save(self) -> None:
        path: Path = self.paths.settings_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self._settings.to_dict(), indent=2) + "\n", encoding="utf-8")

    def output_dir(self) -> Path:
        configured = (self._settings.output_dir or "").strip()
        path = Path(configured).expanduser() if configured else self.paths.output_dir
        path.mkdir(parents=True, exist_ok=True)
        return path.resolve()
