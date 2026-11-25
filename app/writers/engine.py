"""The writers room engine: bible -> season outline -> pilot -> episodes, one saved step at a time."""

from __future__ import annotations

import json
from typing import Any, Callable

from pydantic import BaseModel

from app.consistency import ConsistencyStore
from app.errors import AtelierError, ValidationFailed
from app.llm import JsonLLM
from app.paths import Paths
from app.writers.craft import system_prompt, target_words
from app.writers.formats import WritingFormat, get_format
from app.writers.models import (
    Bible,
    BibleCharacter,
    Outline,
    PilotScript,
    SeriesSettings,
)
from app.writers.store import SeriesStore

PLAN_TEMPERATURE = 0.5
WRITE_TEMPERATURE = 0.8
PILOT_SECONDS = 60

Progress = Callable[[str, int, int, str], None]


def _compact(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def scenes_markdown(title: str, scenes: list[tuple[str, str]]) -> str:
    """The `# Title` / `## Scene` format that app.scriptsplit reads."""
    parts = [f"# {title.strip() or 'Episode'}"]
    for scene_title, text in scenes:
        parts.append(f"## {scene_title.strip() or 'Scene'}\n\n{text.strip()}")
    return "\n\n".join(parts) + "\n"


class WritersRoom:
    def __init__(self, paths: Paths, store: SeriesStore, llm: JsonLLM, consistency: ConsistencyStore) -> None:
        self.paths = paths
        self.store = store
        self.llm = llm
        self.consistency = consistency

    # --- shared helpers ---

    def _format(self, series: SeriesSettings) -> WritingFormat:
        return get_format(self.paths, series.format_id)

    async def _ask(
        self,
        series: SeriesSettings,
        stage: str,
        user: str,
        schema: type[BaseModel],
        *,
        temperature: float,
    ) -> Any:
        system = system_prompt(stage, self._format(series), series.mode, series.feedback, series.language)
        parsed, detail = await self.llm.complete(
            model=series.writer_model,
            system=system,
            user=user,
            schema=schema,
            temperature=temperature,
            retries=1,
        )
        if parsed is None:
            raise ValidationFailed(
                f"Моделът не върна валиден отговор за етап „{stage}“. Опитай пак или смени модела. ({detail[:200]})"
            )
        return parsed

    def _brief(self, series: SeriesSettings) -> str:
        return (
            f"Series title: {series.title}\n"
            f"Idea: {series.idea or '(none given - invent one that fits the format)'}\n"
            f"Mode: {series.mode}\n"
            f"Number of episodes: {series.episode_count}\n"
            f"Minutes per episode: {series.episode_minutes:g} "
            f"(about {target_words(series.episode_minutes)} spoken words)"
        )

    def _catalog_cast(self, series: SeriesSettings) -> list[Any]:
        found = []
        for character_id in series.cast:
            if self.consistency.has_character(character_id):
                found.append(self.consistency.get_character(character_id))
        return found

    def _require_bible(self, slug: str) -> Bible:
        bible = self.store.read_bible(slug)
        if bible is None:
            raise ValidationFailed("Първо генерирай библията на серията.")
        return bible

    def _require_outline(self, slug: str) -> Outline:
        outline = self.store.read_outline(slug)
        if outline is None or not outline.episodes:
            raise ValidationFailed("Първо генерирай плана на сезона.")
        return outline

    @staticmethod
    def _bible_text(bible: Bible) -> str:
        return _compact(bible.model_dump(exclude_none=True))

    # --- stage 1: bible ---

    async def generate_bible(self, slug: str) -> Bible:
        series = self.store.load(slug)
        catalog = self._catalog_cast(series)
        lines = [self._brief(series)]
        if catalog:
            lines.append("Existing characters - keep their names and looks exactly:")
            for hero in catalog:
                profile = hero.profile or {}
                details = ", ".join(
                    f"{key}: {profile[key]}"
                    for key in ("age", "temperament", "look", "outfit", "distinct_marks")
                    if profile.get(key)
                )
                lines.append(f"- {hero.name} (id {hero.id}): {hero.description}. {details}".rstrip(". ") + ".")
        if series.extra_cast.strip():
            lines.append(f"Other characters wanted: {series.extra_cast.strip()}")
        if not catalog and not series.extra_cast.strip():
            lines.append("Invent a small, memorable cast (2-4 characters) that fits the idea.")
        bible = await self._ask(series, "bible", "\n".join(lines), Bible, temperature=PLAN_TEMPERATURE)

        self._bind_catalog(bible, catalog)
        self.store.write_bible(slug, bible)
        return bible

    @staticmethod
    def _bind_catalog(bible: Bible, catalog: list[Any]) -> None:
        """Catalog heroes keep their id and look; a hero the model dropped is added back."""
        for hero in catalog:
            match = next((c for c in bible.characters if c.name.strip().lower() == hero.name.strip().lower()), None)
            if match is None:
                match = BibleCharacter(name=hero.name)
                bible.characters.insert(0, match)
            match.character_id = hero.id
            if not match.look:
                match.look = str((hero.profile or {}).get("look") or hero.description)

    # --- stage 2: outline ---

    async def generate_outline(self, slug: str) -> Outline:
        series = self.store.load(slug)
        bible = self._require_bible(slug)
        wanted = series.episode_count
        user = f"{self._brief(series)}\nBible: {self._bible_text(bible)}"
        outline: Outline | None = None
        for attempt in range(2):
            note = "" if attempt == 0 else f"\nYou returned too few episodes. Return exactly {wanted} episodes."
            parsed = await self._ask(series, "outline", user + note, Outline, temperature=PLAN_TEMPERATURE)
            assert isinstance(parsed, Outline)
            if len(parsed.episodes) >= wanted:
                outline = parsed
                break
        if outline is None:
            raise ValidationFailed(f"Моделът не върна {wanted} епизода в плана. Опитай пак или смени модела.")
        outline.episodes = outline.episodes[:wanted]
        for number, episode in enumerate(outline.episodes, start=1):
            episode.number = number
        self.store.write_outline(slug, outline)
        return outline

    # --- stage 3: pilot ---

    async def generate_pilot(self, slug: str) -> str:
        series = self.store.load(slug)
        bible = self._require_bible(slug)
        outline = self._require_outline(slug)
        user = (
            f"{self._brief(series)}\n"
            f"Pilot length: {PILOT_SECONDS} seconds, Words: {target_words(PILOT_SECONDS / 60)}\n"
            f"Bible: {self._bible_text(bible)}\n"
            f"Season outline: {_compact(outline.model_dump())}"
        )
        pilot = await self._ask(series, "pilot", user, PilotScript, temperature=WRITE_TEMPERATURE)

        markdown = scenes_markdown(
            pilot.title or f"{series.title} - pilot", [(scene.title, scene.text) for scene in pilot.scenes]
        )
        self.store.write_pilot(slug, markdown)
        series = self.store.load(slug)
        series.pilot = {**series.pilot, "status": "pending"}
        self.store.save(series)
        return markdown
