from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Local models often answer numbers or nulls where text is expected; accept them.
_TEXT = ConfigDict(extra="ignore", coerce_numbers_to_str=True)


def _clamp(value: Any, low: float, high: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [str(item) for item in value if item is not None and str(item).strip()]


class SeriesSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    slug: str
    title: str
    idea: str = ""
    mode: Literal["serial", "episodic"] = "serial"
    format_id: str = "horror-narration"
    episode_count: int = 6
    episode_minutes: float = 5.0
    language: str = "English"
    cast: list[str] = Field(default_factory=list)
    extra_cast: str = ""
    style_id: str | None = None
    aspect: str = "16:9"
    # basic / good / frontier / local use the model set for that tier in Settings;
    # custom uses writer_model. Series created before tiers existed stay custom.
    writer_tier: Literal["basic", "good", "frontier", "local", "custom"] = "custom"
    writer_model: str = ""
    feedback: list[str] = Field(default_factory=list)
    pilot: dict[str, Any] = Field(default_factory=lambda: {"status": "none", "notes": ""})
    progress: dict[str, Any] = Field(
        default_factory=lambda: {"state": "idle", "stage": "", "done": 0, "total": 0, "message": ""}
    )
    created_at: str = ""
    updated_at: str = ""

    @field_validator("episode_count", mode="before")
    @classmethod
    def _count(cls, value: Any) -> int:
        return int(_clamp(value, 1, 30, 6))

    @field_validator("episode_minutes", mode="before")
    @classmethod
    def _minutes(cls, value: Any) -> float:
        return _clamp(value, 0.5, 60, 5.0)

    @field_validator("cast", "feedback", mode="before")
    @classmethod
    def _lists(cls, value: Any) -> list[str]:
        return _str_list(value)

    @field_validator("language", mode="before")
    @classmethod
    def _language(cls, value: Any) -> str:
        return str(value or "").strip() or "English"


class BibleCharacter(BaseModel):
    model_config = _TEXT

    name: str = Field(min_length=1)
    role: str = ""
    want: str = ""
    need: str = ""
    flaw: str = ""
    voice: str = ""
    catchphrases: list[str] = Field(default_factory=list)
    never: list[str] = Field(default_factory=list)
    look: str = ""
    arc: str = ""
    character_id: str | None = None

    _lists = field_validator("catchphrases", "never", mode="before")(lambda cls, v: _str_list(v))


class Bible(BaseModel):
    model_config = _TEXT

    logline: str = Field(min_length=1)
    world: str = ""
    tone: str = ""
    themes: list[str] = Field(default_factory=list)
    rules: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    characters: list[BibleCharacter] = Field(default_factory=list)
    running_gags: list[str] = Field(default_factory=list)

    _lists = field_validator("themes", "rules", "locations", "running_gags", mode="before")(
        lambda cls, v: _str_list(v)
    )


class OutlineEpisode(BaseModel):
    model_config = _TEXT

    number: int = 0
    title: str = ""
    logline: str = ""
    a_plot: str = ""
    b_plot: str = ""
    beats: list[str] = Field(default_factory=list)
    ending: str = ""
    characters: list[str] = Field(default_factory=list)
    act: str = ""

    _lists = field_validator("beats", "characters", mode="before")(lambda cls, v: _str_list(v))


class Outline(BaseModel):
    model_config = _TEXT

    season_arc: str = ""
    episodes: list[OutlineEpisode] = Field(default_factory=list)


class ScenePlanItem(BaseModel):
    model_config = _TEXT

    title: str = "Scene"
    goal: str = ""
    words: int = 120


class ScenePlan(BaseModel):
    model_config = _TEXT

    scenes: list[ScenePlanItem] = Field(min_length=1)


class SceneText(BaseModel):
    model_config = _TEXT

    text: str = Field(min_length=1)


class EpisodeSummary(BaseModel):
    model_config = _TEXT

    summary: str = ""
    changes: list[str] = Field(default_factory=list)

    _lists = field_validator("changes", mode="before")(lambda cls, v: _str_list(v))


class PilotScene(BaseModel):
    model_config = _TEXT

    title: str = "Scene"
    text: str = Field(min_length=1)


class PilotScript(BaseModel):
    model_config = _TEXT

    title: str = ""
    scenes: list[PilotScene] = Field(min_length=1)
