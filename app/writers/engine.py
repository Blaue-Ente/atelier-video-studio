"""The writers room engine: bible -> season outline -> pilot -> episodes, one saved step at a time."""

from __future__ import annotations

import json
import time
from typing import Any, Callable

from pydantic import BaseModel

from app.consistency import ConsistencyStore
from app.errors import AtelierError, ValidationFailed
from app.llm import JsonLLM
from app.paths import Paths
from app.writers.craft import clean_text, system_prompt, target_words, trim_words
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
PLAN_STAGES = {"bible", "outline"}
# The cloud tiers plan one step up; frontier has nothing above it and local stays on the machine.
PLAN_BOOST = {"basic": "good", "good": "frontier"}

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
    def __init__(
        self, paths: Paths, store: SeriesStore, llm: JsonLLM, consistency: ConsistencyStore, settings: Any = None
    ) -> None:
        self.paths = paths
        self.store = store
        self.llm = llm
        self.consistency = consistency
        self.settings = settings  # SettingsStore; None in unit tests (series use their own model)
        from app.ffmpeg_util import Ffmpeg
        from app.writers.references import ReferenceAnalyzer, ReferenceStore

        self.references = ReferenceStore(store)
        self.analyzer = ReferenceAnalyzer(Ffmpeg())

    # --- shared helpers ---

    def models_for(self, series: SeriesSettings) -> dict[str, str]:
        """The model for planning (bible, outline) and for writing everything else."""
        if series.writer_tier == "custom" or self.settings is None:
            return {"tier": series.writer_tier, "plan": series.writer_model, "write": series.writer_model}
        current = self.settings.current
        tiers = current.writer_tiers
        write = tiers[series.writer_tier]
        plan = write
        if current.writer_plan_boost and series.writer_tier in PLAN_BOOST:
            plan = tiers[PLAN_BOOST[series.writer_tier]]
        return {"tier": series.writer_tier, "plan": plan, "write": write}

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
        style = self.references.style(series.slug)
        system = system_prompt(
            stage, self._format(series), series.mode, series.feedback, series.language,
            style.as_prompt() if style else "",
        )
        models = self.models_for(series)
        parsed, detail = await self.llm.complete(
            model=models["plan"] if stage in PLAN_STAGES else models["write"],
            system=system,
            user=user,
            schema=schema,
            temperature=temperature,
            retries=1,
            # A scene answered as plain narration is still the scene; structured stages stay strict.
            text_field="text" if stage == "scene" else None,
        )
        if parsed is None:
            raise ValidationFailed(
                f"Моделът не върна валиден отговор за етап „{stage}“. Опитай пак или смени модела от „Настройки“ на серията (CLI: series set --model). ({detail[:200]})"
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
        """Catalog heroes keep their id and look; a hero the model dropped is added back.
        Any other character_id the model invented is cleared."""
        for character in bible.characters:
            character.character_id = None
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
            if len(parsed.episodes) >= wanted:
                outline = parsed
                break
        if outline is None:
            raise ValidationFailed(f"Моделът не върна {wanted} епизода в плана. Опитай пак или смени модела от „Настройки“ на серията (CLI: series set --model).")
        outline.episodes = outline.episodes[:wanted]
        for number, episode in enumerate(outline.episodes, start=1):
            episode.number = number
        self.store.write_outline(slug, outline)
        return outline

    # --- stage 3: pilot ---

    @staticmethod
    def _season_brief(outline: Outline) -> str:
        """Arc, titles and loglines only: a 30-episode outline would not fit a local model's context."""
        lines = [f"Season arc: {outline.season_arc}"] if outline.season_arc else []
        lines += [f"{e.number}. {e.title} - {e.logline}" for e in outline.episodes]
        return "\n".join(lines)

    async def generate_pilot(self, slug: str) -> str:
        series = self.store.load(slug)
        bible = self._require_bible(slug)
        outline = self._require_outline(slug)
        user = (
            f"{self._brief(series)}\n"
            f"Pilot length: {PILOT_SECONDS} seconds, Words: {target_words(PILOT_SECONDS / 60)}\n"
            f"Bible: {self._bible_text(bible)}\n"
            f"Season in brief: {self._season_brief(outline)}"
        )
        pilot = await self._ask(series, "pilot", user, PilotScript, temperature=WRITE_TEMPERATURE)
        target = target_words(PILOT_SECONDS / 60)
        limit = round(target * 1.15)
        scenes = [(scene.title, clean_text(scene.text)) for scene in pilot.scenes]
        total = sum(len(text.split()) for _, text in scenes)
        if total > limit * 1.3:
            # A "60 s" spot that runs three minutes cannot test the style; ask for a shorter cut first.
            draft = _compact({"title": pilot.title, "scenes": [{"title": t, "text": x} for t, x in scenes]})
            shorter = await self._ask(
                series,
                "pilot",
                f"Shorten this pilot to about {target} words in total. Keep the scenes, the hook and the "
                f"last line; cut descriptions first. Words: {target}.\n\nPilot: {draft}",
                PilotScript,
                temperature=PLAN_TEMPERATURE,
            )
            pilot.title = shorter.title or pilot.title
            scenes = [(scene.title, clean_text(scene.text)) for scene in shorter.scenes]
            total = sum(len(text.split()) for _, text in scenes)
        if total > limit:
            # Last resort: each scene keeps its share of the word budget, cut at a sentence.
            scenes = [
                (title, trim_words(text, max(10, round(limit * len(text.split()) / total))))
                for title, text in scenes
            ]
        markdown = scenes_markdown(pilot.title or f"{series.title} - pilot", scenes)
        self.store.write_pilot(slug, markdown)
        series = self.store.load(slug)
        series.pilot = {**series.pilot, "status": "pending"}
        self.store.save(series)
        return markdown

    # --- stage 4: episodes ---

    async def generate_episodes(
        self,
        slug: str,
        numbers: list[int] | None = None,
        regenerate: bool = False,
        progress: Progress | None = None,
    ) -> list[int]:
        """Write episodes scene by scene. Saves after each episode; returns the numbers written."""
        series = self.store.load(slug)
        bible = self._require_bible(slug)
        outline = self._require_outline(slug)
        explicit = {int(n) for n in numbers or []}
        wanted = [e for e in outline.episodes if not explicit or e.number in explicit]
        todo = []
        for episode in wanted:
            existing = self.store.read_episode(slug, episode.number)
            if existing is not None:
                edited = bool(existing[1].get("edited"))
                if not regenerate or (edited and episode.number not in explicit):
                    continue
            todo.append(episode)
        written: list[int] = []
        for index, episode in enumerate(todo):
            if progress:
                progress("episodes", index, len(todo), f"Епизод {episode.number}")
            await self._write_episode(series, bible, outline, episode, progress, index, len(todo))
            written.append(episode.number)
        if progress:
            progress("episodes", len(todo), len(todo), "Епизодите са готови")
        return written

    def _previously(self, series: SeriesSettings, number: int) -> str:
        if series.mode != "serial":
            return ""
        lines = []
        for earlier in range(1, number):
            found = self.store.read_episode(series.slug, earlier)
            if found and found[1].get("summary"):
                lines.append(f"Episode {earlier}: {found[1]['summary']}")
        return ("Previously in the season:\n" + "\n".join(lines)) if lines else ""

    @staticmethod
    def _scale_words(words: list[int], target: int) -> list[int]:
        """Spread the episode's target words over the planned scenes, keeping their proportions."""
        safe = [max(1, int(w or 1)) for w in words]
        total = sum(safe)
        scaled = [max(30, round(w * target / total)) for w in safe]
        scaled[-1] = max(30, scaled[-1] + target - sum(scaled))
        return scaled

    @staticmethod
    def _max_scenes(target: int) -> int:
        """About 40+ words per scene, 1-8 scenes: a 30 s episode is one scene, not seven."""
        return max(1, min(8, target // 40))

    @staticmethod
    def _fit_plan(scenes: list, limit: int) -> list:
        """Keep the opening scenes and the planned last scene (it carries the ending)."""
        from app.writers.models import ScenePlanItem

        if len(scenes) <= limit:
            return scenes
        if limit == 1:
            return [
                ScenePlanItem(
                    title=scenes[0].title,
                    goal="; ".join(f"{s.title}: {s.goal}" for s in scenes),
                    words=sum(s.words for s in scenes),
                )
            ]
        return scenes[: limit - 1] + [scenes[-1]]

    async def _write_episode(self, series, bible, outline, episode, progress, index, total) -> None:
        from app.writers.checks import check_episode
        from app.writers.models import EpisodeSummary, ScenePlan, SceneText

        target = target_words(series.episode_minutes)
        most = self._max_scenes(target)
        bible_text = self._bible_text(bible)
        entry = _compact(episode.model_dump())
        header = f"Episode {episode.number}: {episode.title}"
        plan_user = "\n".join(
            part
            for part in (
                header,
                self._brief(series),
                f"Season arc: {outline.season_arc}" if series.mode == "serial" and outline.season_arc else "",
                f"Bible: {bible_text}",
                f"This episode in the outline: {entry}",
                self._previously(series, episode.number),
                f"Target words for the whole episode: {target}. Plan between {min(2, most)} and {most} scenes.",
            )
            if part
        )
        plan = await self._ask(series, "scene_plan", plan_user, ScenePlan, temperature=PLAN_TEMPERATURE)
        plan.scenes = self._fit_plan(plan.scenes, most)
        words = self._scale_words([scene.words for scene in plan.scenes], target)
        plan_list = "\n".join(f"{i + 1}. {s.title} - {s.goal}" for i, s in enumerate(plan.scenes))
        written: list[tuple[str, str]] = []
        for number, (scene, scene_words) in enumerate(zip(plan.scenes, words), start=1):
            if progress:
                progress("episodes", index, total, f"Епизод {episode.number}, сцена {number}/{len(plan.scenes)}")
            tail = " ".join(written[-1][1].split()[-120:]) if written else ""
            scene_user = "\n".join(
                part
                for part in (
                    header,
                    f"Bible: {bible_text}",
                    f"Episode outline: {entry}",
                    f"Scene plan:\n{plan_list}",
                    f"Write scene {number} of {len(plan.scenes)}: {scene.title} - {scene.goal}",
                    "This is the opening scene: follow the hook rules." if number == 1 else "",
                    f"End of the previous scene: ...{tail}" if tail else "",
                    "This is the last scene: deliver the episode ending from the outline." if number == len(plan.scenes) else "",
                    f"Words: {scene_words}. Never write more than {round(scene_words * 1.15)} words: the narration is timed.",
                )
                if part
            )
            text = await self._ask(series, "scene", scene_user, SceneText, temperature=WRITE_TEMPERATURE)
            draft = clean_text(text.text)
            limit = round(scene_words * 1.15)
            if len(draft.split()) > limit * 1.3:
                # Small models overshoot many times over; cutting the text would lose the scene's ending.
                shorter = await self._ask(
                    series,
                    "scene",
                    "\n".join(
                        (
                            header,
                            f"Shorten this scene to about {scene_words} words. Keep its key moments, "
                            "its last beat and its ending line; cut descriptions first.",
                            f"Words: {scene_words}. Never write more than {limit} words.",
                            "",
                            "Scene:",
                            draft,
                        )
                    ),
                    SceneText,
                    temperature=PLAN_TEMPERATURE,
                )
                draft = clean_text(shorter.text)
            written.append((scene.title, trim_words(draft, limit)))
        markdown = scenes_markdown(episode.title or f"Episode {episode.number}", written)
        summary = await self._ask(
            series,
            "summary",
            f"Episode {episode.number}: {episode.title}\n\n{markdown}",
            EpisodeSummary,
            temperature=PLAN_TEMPERATURE,
        )
        checks = check_episode(markdown, target=target, serial=series.mode == "serial", ending=episode.ending)
        self.store.write_episode(
            series.slug,
            episode.number,
            markdown,
            {
                "title": episode.title,
                "summary": summary.summary,
                "changes": summary.changes,
                "words": checks["words"],
                "seconds": checks["seconds"],
                "checks": checks,
                "edited": False,
                "written_at": time.time(),
            },
        )

    # --- stage 0: style references ---

    async def analyze_references(self, slug: str, progress: Progress | None = None) -> None:
        """Turn each new reference into text and numbers, then condense all of them into style notes."""
        import asyncio

        from app.writers.references import StyleNotes, describe_for_prompt

        series = self.store.load(slug)
        items = self.references.scan(slug)
        if not items:
            self.references.write_style(slug, None)
            return
        folder = self.references.folder(slug)
        for index, item in enumerate(items):
            if self.references.analysis(slug, item.id) is not None:
                continue
            if progress:
                progress("references", index, len(items), f"Анализирам {item.source}")
            if item.kind == "link":
                data = await asyncio.to_thread(self.analyzer.analyze_link, item.source)
            else:
                data = await asyncio.to_thread(self.analyzer.analyze_video, folder / item.source, folder / item.id)
            self.references.write_analysis(slug, item.id, data)
        if progress:
            progress("references", len(items), len(items), "Извличам стила")
        texts = [describe_for_prompt(i, self.references.analysis(slug, i.id) or {}) for i in items]
        notes = await self._ask(
            series, "style", "\n\n".join(texts), StyleNotes, temperature=PLAN_TEMPERATURE
        )
        self.references.write_style(slug, notes)

    # --- all stages ---

    async def run(
        self,
        slug: str,
        stage: str,
        numbers: list[int] | None = None,
        regenerate: bool = False,
        progress: Progress | None = None,
    ) -> None:
        def report(name: str, message: str) -> None:
            if progress:
                progress(name, 0, 1, message)

        if stage not in {"references", "bible", "outline", "pilot", "episodes", "all"}:
            raise ValidationFailed(f"Непознат етап „{stage}“.")
        if stage == "references" or (
            stage == "all" and self.references.items(slug) and self.references.style(slug) is None
        ):
            report("references", "Анализирам референциите")
            await self.analyze_references(slug, progress)
            if stage == "references":
                return
        if stage in {"bible", "all"} and (stage == "bible" or self.store.read_bible(slug) is None):
            report("bible", "Пиша библията")
            await self.generate_bible(slug)
        if stage in {"outline", "all"} and (stage == "outline" or self.store.read_outline(slug) is None):
            report("outline", "Пиша плана на сезона")
            await self.generate_outline(slug)
        if stage in {"pilot", "all"} and (stage == "pilot" or not self.store.read_pilot(slug)):
            report("pilot", "Пиша пилота")
            await self.generate_pilot(slug)
        if stage in {"episodes", "all"}:
            await self.generate_episodes(slug, numbers, regenerate=regenerate, progress=progress)
