"""Writers room: formats, series store, prompts, engine, runner and export."""

from __future__ import annotations

import pytest

from app.errors import AtelierError

BUILTIN_FORMATS = {
    "horror-narration",
    "true-story",
    "micro-series",
    "sitcom-shorts",
    "explainer",
    "history-pov",
    "sleep-story",
}


# ---------- Task 1: writing formats ----------


def test_builtin_formats_load(runtime):
    from app.writers.formats import get_format, list_formats

    ids = {f.id for f in list_formats(runtime.paths)}
    assert BUILTIN_FORMATS <= ids
    assert get_format(runtime.paths, "sitcom-shorts").default_mode == "episodic"
    assert get_format(runtime.paths, "horror-narration").default_mode == "serial"
    sleep = get_format(runtime.paths, "sleep-story")
    assert sleep.minutes["min"] == 20 and sleep.minutes["max"] == 60


def test_user_format_overrides_builtin(runtime):
    from app.writers.formats import get_format, list_formats

    folder = runtime.paths.data_dir / "writing_formats"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "explainer.yaml").write_text(
        "id: explainer\nname: Mine\ndescription: my own\ndefault_mode: episodic\n"
        "minutes: {min: 1, max: 3, default: 2}\n",
        encoding="utf-8",
    )
    assert get_format(runtime.paths, "explainer").name == "Mine"
    assert sum(1 for f in list_formats(runtime.paths) if f.id == "explainer") == 1


def test_unknown_format_404(runtime):
    from app.writers.formats import get_format

    with pytest.raises(AtelierError) as info:
        get_format(runtime.paths, "no-such-format")
    assert info.value.status_code == 404


# ---------- Task 2: series store ----------


def test_slug_transliterates_cyrillic():
    from app.writers.store import series_slug

    assert series_slug("Мо и Пип", set()) == "mo-i-pip"
    assert series_slug("Мо и Пип", {"mo-i-pip"}) == "mo-i-pip-2"
    assert series_slug("Щъркел Юли", set()) == "shtarkel-yuli"
    assert series_slug("!!!", set()) == "series-1"
    assert len(series_slug("a" * 200, set())) <= 60


def test_create_and_reload_series(runtime):
    from app.writers.store import SeriesStore

    store = SeriesStore(runtime.paths)
    created = store.create(
        {"title": "After the Shutdown", "idea": "power goes out forever", "mode": "serial",
         "format_id": "horror-narration", "episode_count": 40, "episode_minutes": 12},
        default_model="x-ai/grok-4-fast",
    )
    assert created.slug == "after-the-shutdown"
    loaded = store.load("after-the-shutdown")
    assert loaded.episode_count == 30
    assert loaded.writer_model == "x-ai/grok-4-fast"
    assert loaded.language == "English"
    again = store.create({"title": "After the Shutdown", "format_id": "horror-narration"}, default_model="m")
    assert again.slug == "after-the-shutdown-2"
    assert {item["slug"] for item in store.list()} == {"after-the-shutdown", "after-the-shutdown-2"}


def test_missing_series_404(runtime):
    from app.writers.store import SeriesStore

    with pytest.raises(AtelierError) as info:
        SeriesStore(runtime.paths).load("nope")
    assert info.value.status_code == 404


def test_episode_roundtrip(runtime):
    from app.writers.store import SeriesStore

    store = SeriesStore(runtime.paths)
    slug = store.create({"title": "Fox Tales", "format_id": "sitcom-shorts"}, default_model="m").slug
    store.write_episode(slug, 2, "# T\n\n## A\n\ntext", {"edited": True})
    md, meta = store.read_episode(slug, 2)
    assert md == "# T\n\n## A\n\ntext"
    assert meta["edited"] is True
    assert store.read_episode(slug, 1) is None
    assert store.episode_numbers(slug) == [2]


# ---------- Task 3: craft prompts and checks ----------


def test_target_words():
    from app.writers.craft import target_words

    assert target_words(1) == 156
    assert target_words(12) == 1872


def test_prompt_carries_stage_mode_and_feedback(runtime):
    from app.writers.craft import system_prompt
    from app.writers.formats import get_format

    fmt = get_format(runtime.paths, "horror-narration")
    serial = system_prompt("outline", fmt, "serial", [], "English")
    assert serial.splitlines()[0] == "[stage:outline]"
    assert "25%" in serial and "cliffhanger" in serial.lower()
    assert "Producer notes" not in serial
    episodic = system_prompt("outline", fmt, "episodic", ["less gore"], "English")
    assert "standalone" in episodic
    assert episodic.index("Producer notes (mandatory):") < episodic.index("less gore")
    assert "Write in English" in system_prompt("scene", fmt, "serial", [], "English")


def test_check_episode_flags_greeting_and_length():
    from app.writers.checks import check_episode

    good = "# Ep\n\n## One\n\n" + " ".join(["word"] * 150)
    result = check_episode(good, target=156, serial=True, ending="A door opens.")
    assert result["length_ok"] and result["no_greeting"] and result["no_empty_scene"] and result["has_ending"]
    assert result["words"] == 150
    bad = "# Ep\n\n## One\n\nHey guys, welcome back. " + " ".join(["word"] * 10) + "\n\n## Two\n\n"
    result = check_episode(bad, target=156, serial=True, ending="")
    assert not result["length_ok"] and not result["no_greeting"] and not result["has_ending"]
    assert check_episode(good, target=156, serial=False, ending="")["has_ending"] is True


# ---------- Task 4: engine — bible, outline, pilot ----------

import json as _json
import re as _re

from app.errors import ProviderError, ValidationFailed


class FakeWriterLLM:
    """Routes on the `[stage:x]` first line of the system prompt and returns canned JSON."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.systems: list[str] = []
        self.outline_count: int | None = None
        self.plan_scenes = 3
        self.version = 1
        self.fail_on = None  # callable(stage, user) -> bool

    async def __call__(self, *, system, user, model, images=None):
        stage = system.splitlines()[0][len("[stage:"):-1]
        self.calls.append((stage, user))
        self.systems.append(system)
        if self.fail_on and self.fail_on(stage, user):
            raise ProviderError("model went away", status_code=502, kind="provider")
        if stage == "bible":
            return _json.dumps({
                "logline": "A fox fixes the town.",
                "world": "A small town", "tone": "warm",
                "characters": [{"name": "Pip", "role": "mechanic", "voice": "quick"}, {"name": "Mo", "role": "friend"}],
            })
        if stage == "outline":
            wanted = int(_re.search(r"Number of episodes: (\d+)", user).group(1))
            count = self.outline_count if self.outline_count is not None else wanted
            return _json.dumps({"season_arc": "arc", "episodes": [
                {"number": i, "title": f"Episode {i} title", "logline": f"log {i}", "beats": ["a", "b"],
                 "ending": f"Hook {i}", "characters": ["Pip"]}
                for i in range(1, count + 1)
            ]})
        if stage == "pilot":
            return _json.dumps({"title": "Pilot", "scenes": [
                {"title": "Hook", "text": "6:52 a.m. The lights die."},
                {"title": "Promise", "text": "Pip has one night to fix it."},
            ]})
        if stage == "scene_plan":
            return _json.dumps({"scenes": [
                {"title": f"Scene {i}", "goal": f"goal {i}", "words": 40} for i in range(1, self.plan_scenes + 1)
            ]})
        if stage == "scene":
            words = int(_re.search(r"Words: (\d+)", user).group(1))
            return _json.dumps({"text": f"Version {self.version}. " + " ".join(["word"] * words)})
        if stage == "summary":
            number = _re.search(r"Episode (\d+)", user).group(1)
            return _json.dumps({"summary": f"SUMMARY-OF-E{number}", "changes": [f"change {number}"]})
        raise AssertionError(stage)


@pytest.fixture
def room(runtime):
    from app.llm import JsonLLM
    from app.writers.engine import WritersRoom
    from app.writers.store import SeriesStore

    fake = FakeWriterLLM()
    store = SeriesStore(runtime.paths)
    writers = WritersRoom(runtime.paths, store, JsonLLM(runtime.secrets, chat_fn=fake), runtime.consistency)
    writers.fake = fake
    return writers


def _new_series(room, **overrides):
    payload = {"title": "Fox Tales", "idea": "a fox mechanic", "mode": "serial",
               "format_id": "micro-series", "episode_count": 3, "episode_minutes": 1}
    payload.update(overrides)
    return room.store.create(payload, default_model="test-model").slug


async def test_bible_uses_catalog_cast(room, runtime):
    runtime.consistency.save_character(
        {"id": "pip", "name": "Pip", "description": "a small orange fox in blue overalls",
         "profile": {"temperament": "cheerful"}}
    )
    slug = _new_series(room, cast=["pip", "deleted-hero"])
    bible = await room.generate_bible(slug)
    stage, user = room.fake.calls[0]
    assert stage == "bible" and "a small orange fox in blue overalls" in user
    pip = next(c for c in bible.characters if c.name == "Pip")
    assert pip.character_id == "pip"
    assert room.store.read_bible(slug).characters[0].name == "Pip"


async def test_outline_trims_extra_episodes(room):
    slug = _new_series(room)
    await room.generate_bible(slug)
    room.fake.outline_count = 5
    outline = await room.generate_outline(slug)
    assert [e.number for e in outline.episodes] == [1, 2, 3]
    assert len(room.store.read_outline(slug).episodes) == 3


async def test_outline_too_few_retries_then_fails(room):
    slug = _new_series(room)
    await room.generate_bible(slug)
    room.fake.outline_count = 2
    with pytest.raises(ValidationFailed):
        await room.generate_outline(slug)
    assert [s for s, _ in room.fake.calls].count("outline") == 2


async def test_outline_requires_bible(room):
    slug = _new_series(room)
    with pytest.raises(ValidationFailed, match="библията"):
        await room.generate_outline(slug)


async def test_pilot_is_markdown_scenes_and_pending(room):
    from app.scriptsplit import split_script

    slug = _new_series(room)
    await room.generate_bible(slug)
    await room.generate_outline(slug)
    pilot = await room.generate_pilot(slug)
    assert pilot.startswith("# ") and "\n## " in pilot
    assert len(split_script(pilot)) == 2
    assert room.store.read_pilot(slug) == pilot
    assert room.store.load(slug).pilot["status"] == "pending"


async def test_feedback_reaches_every_prompt(room):
    slug = _new_series(room)
    series = room.store.load(slug)
    series.feedback = ["warmer colours, less shouting"]
    room.store.save(series)
    await room.generate_bible(slug)
    await room.generate_outline(slug)
    assert all("warmer colours, less shouting" in system for system in room.fake.systems)


# ---------- Task 5: engine — episodes ----------


async def _ready(room, **overrides):
    slug = _new_series(room, **overrides)
    await room.generate_bible(slug)
    await room.generate_outline(slug)
    return slug


async def test_episodes_written_scene_by_scene(room):
    from app.scriptsplit import split_script

    slug = await _ready(room, episode_count=2)
    room.fake.calls.clear()
    written = await room.generate_episodes(slug)
    assert written == [1, 2]
    stages = [s for s, _ in room.fake.calls]
    assert stages == (["scene_plan"] + ["scene"] * 3 + ["summary"]) * 2
    md, meta = room.store.read_episode(slug, 1)
    assert len(split_script(md)) == 3
    assert meta["summary"] == "SUMMARY-OF-E1" and meta["edited"] is False
    assert meta["checks"]["target_words"] == 156


async def test_scene_words_follow_the_episode_target(room):
    slug = await _ready(room, episode_count=1, episode_minutes=2)
    room.fake.calls.clear()
    await room.generate_episodes(slug)
    asked = [int(_re.search(r"Words: (\d+)", u).group(1)) for s, u in room.fake.calls if s == "scene"]
    assert abs(sum(asked) - 312) <= 3


async def test_serial_passes_previous_summaries(room):
    slug = await _ready(room, episode_count=2)
    await room.generate_episodes(slug)
    plans = [u for s, u in room.fake.calls if s == "scene_plan"]
    assert "SUMMARY-OF-E1" in plans[1]


async def test_episodic_does_not_pass_previous_summaries(room):
    slug = await _ready(room, episode_count=2, mode="episodic", format_id="sitcom-shorts")
    await room.generate_episodes(slug)
    plans = [u for s, u in room.fake.calls if s == "scene_plan"]
    assert "SUMMARY-OF-E1" not in plans[1]


async def test_finished_episodes_are_skipped(room):
    slug = await _ready(room, episode_count=2)
    await room.generate_episodes(slug)
    room.fake.calls.clear()
    assert await room.generate_episodes(slug) == []
    assert room.fake.calls == []


async def test_edited_episode_not_overwritten(room):
    slug = await _ready(room, episode_count=2)
    await room.generate_episodes(slug)
    room.store.write_episode(slug, 1, "# Mine\n\n## A\n\nhand written", {"edited": True})
    room.fake.version = 2
    await room.generate_episodes(slug, regenerate=True)
    assert room.store.read_episode(slug, 1)[0] == "# Mine\n\n## A\n\nhand written"
    assert "Version 2." in room.store.read_episode(slug, 2)[0]
    await room.generate_episodes(slug, [1], regenerate=True)
    assert "Version 2." in room.store.read_episode(slug, 1)[0]


async def test_failure_keeps_finished_episodes(room):
    slug = await _ready(room, episode_count=2)
    room.fake.fail_on = lambda stage, user: stage == "scene" and user.startswith("Episode 2:")
    with pytest.raises(ProviderError):
        await room.generate_episodes(slug)
    assert room.store.episode_numbers(slug) == [1]


async def test_episodes_require_outline(room):
    slug = _new_series(room)
    await room.generate_bible(slug)
    with pytest.raises(ValidationFailed, match="плана"):
        await room.generate_episodes(slug)


async def test_run_all_from_scratch(room):
    slug = _new_series(room, episode_count=2)
    seen = []
    await room.run(slug, "all", progress=lambda stage, done, total, message: seen.append(stage))
    assert room.store.read_bible(slug) and room.store.read_outline(slug) and room.store.read_pilot(slug)
    assert room.store.episode_numbers(slug) == [1, 2]
    assert {"bible", "outline", "pilot", "episodes"} <= set(seen)


# ---------- Task 6: runner, export, runtime ----------


@pytest.fixture
def mrt(montage_runtime):
    """The full runtime (Montage included) with a fake writer model."""
    fake = FakeWriterLLM()
    montage_runtime.montage.llm.chat_fn = fake
    montage_runtime.writers.fake = fake
    return montage_runtime


def test_runtime_wires_the_writers_room(mrt):
    assert mrt.writers.llm is mrt.montage.llm
    assert mrt.writers.settings is mrt.settings
    assert mrt.settings.current.writer_default_tier == "good"


async def test_runner_reports_done(mrt):
    slug = _new_series(mrt.writers, episode_count=1)
    progress = mrt.series_runner.start(slug, "all")
    assert progress["state"] == "running"
    with pytest.raises(AtelierError) as info:
        mrt.series_runner.start(slug, "all")
    assert info.value.status_code == 409
    await mrt.series_runner.wait(slug)
    assert mrt.series_runner.status(slug)["state"] == "done"
    assert mrt.series.episode_numbers(slug) == [1]


async def test_runner_error_state_on_failure(mrt):
    slug = _new_series(mrt.writers, episode_count=1)
    mrt.writers.fake.fail_on = lambda stage, user: stage == "outline"
    mrt.series_runner.start(slug, "all")
    await mrt.series_runner.wait(slug)
    status = mrt.series_runner.status(slug)
    assert status["state"] == "error" and "model went away" in status["message"]
    assert mrt.series.read_bible(slug) is not None


def test_running_without_task_becomes_interrupted(mrt):
    slug = _new_series(mrt.writers)
    series = mrt.series.load(slug)
    series.progress = {"state": "running", "stage": "episodes", "done": 1, "total": 3, "message": ""}
    mrt.series.save(series)
    assert mrt.series_runner.status(slug)["state"] == "interrupted"
    assert mrt.series.load(slug).progress["state"] == "interrupted"


async def test_export_episode_creates_project_with_hero_and_style(mrt):
    from app.writers.export import export_episode, export_pilot

    mrt.consistency.save_character({"id": "pip", "name": "Pip", "description": "fox", "profile": {"style_id": "anime-ghibli"}})
    slug = _new_series(mrt.writers, episode_count=1, cast=["pip"], style_id="pixar-3d", aspect="9:16")
    await mrt.writers.run(slug, "all")
    name = export_episode(mrt.montage, mrt.series, slug, 1)
    assert name == f"{slug}-e01"
    project = mrt.montage.get_project(name)
    assert len(project.scenes) == 3
    assert project.style_id == "pixar-3d" and project.character_id == "pip" and project.aspect == "9:16"
    with pytest.raises(AtelierError) as info:
        export_episode(mrt.montage, mrt.series, slug, 1)
    assert info.value.status_code == 409
    export_episode(mrt.montage, mrt.series, slug, 1, overwrite=True)
    assert export_pilot(mrt.montage, mrt.series, slug) == f"{slug}-pilot"
    assert len(mrt.montage.get_project(f"{slug}-pilot").scenes) == 2


def test_export_missing_episode_fails(mrt):
    from app.writers.export import export_episode

    slug = _new_series(mrt.writers)
    with pytest.raises(ValidationFailed):
        export_episode(mrt.montage, mrt.series, slug, 1)


async def test_short_episode_gets_few_scenes_and_keeps_its_length(room):
    """A 30 s episode (78 words) must not be split into 7 scenes of 30+ words (found with qwen2.5:7b)."""
    slug = await _ready(room, episode_count=1, episode_minutes=0.5)
    room.fake.plan_scenes = 7
    room.fake.calls.clear()
    await room.generate_episodes(slug)
    asked = [int(_re.search(r"Words: (\d+)", u).group(1)) for s, u in room.fake.calls if s == "scene"]
    assert len(asked) <= 2
    assert abs(sum(asked) - 78) <= 0.2 * 78
    last_scene_user = [u for s, u in room.fake.calls if s == "scene"][-1]
    assert "Scene 7" in last_scene_user  # the planned ending scene is kept


async def test_invented_character_ids_are_dropped(room, runtime):
    """qwen2.5:7b gave a non-catalog character `character_id: 2`; only real catalog ids may stay."""
    runtime.consistency.save_character({"id": "pip", "name": "Pip", "description": "fox"})
    slug = _new_series(room, cast=["pip"])
    original = room.fake.__call__

    async def with_fake_id(*, system, user, model, images=None):
        raw = await original(system=system, user=user, model=model, images=images)
        if system.startswith("[stage:bible]"):
            data = _json.loads(raw)
            data["characters"][1]["character_id"] = 2
            raw = _json.dumps(data)
        return raw

    room.llm.chat_fn = with_fake_id
    bible = await room.generate_bible(slug)
    assert {c.name: c.character_id for c in bible.characters} == {"Pip": "pip", "Mo": None}


def test_clean_text_removes_html():
    from app.writers.craft import clean_text

    assert clean_text("One. <br><br>Two.<br/>Three <b>bold</b>") == "One.\n\nTwo.\n\nThree bold"
    assert clean_text("a\n\n\n\nb") == "a\n\nb"


async def test_generated_text_is_cleaned(room):
    slug = await _ready(room, episode_count=1)
    original = room.fake.__call__

    async def with_html(*, system, user, model, images=None):
        raw = await original(system=system, user=user, model=model, images=images)
        if system.startswith("[stage:scene]") or system.startswith("[stage:pilot]"):
            raw = raw.replace("word", "word<br>", 1).replace("Pip has", "Pip <br><br>has")
        return raw

    room.llm.chat_fn = with_html
    pilot = await room.generate_pilot(slug)
    await room.generate_episodes(slug)
    assert "<br" not in pilot
    assert "<br" not in room.store.read_episode(slug, 1)[0]


def test_trim_words_cuts_at_a_sentence():
    from app.writers.craft import trim_words

    text = "One two three. Four five six.\n\nSeven eight nine ten. Eleven."
    assert trim_words(text, 7) == "One two three. Four five six."
    assert trim_words(text, 10) == "One two three. Four five six.\n\nSeven eight nine ten."
    assert trim_words(text, 100) == text
    assert trim_words("a b c d e f", 3) == "a b c"


async def test_long_winded_model_still_fits_the_episode(room):
    """qwen2.5:7b wrote 1600 words for a 78-word episode; scenes are capped near their target."""
    slug = await _ready(room, episode_count=1, episode_minutes=1)
    original = room.fake.__call__

    async def five_times(*, system, user, model, images=None):
        if system.startswith("[stage:scene]"):
            words = int(_re.search(r"Words: (\d+)", user).group(1))
            assert "Never write more than" in user
            return _json.dumps({"text": " ".join(["Word five."] * (words * 5 // 2))})
        return await original(system=system, user=user, model=model, images=images)

    room.llm.chat_fn = five_times
    await room.generate_episodes(slug)
    meta = room.store.read_episode(slug, 1)[1]
    assert meta["checks"]["length_ok"], meta["checks"]


async def test_overlong_scene_is_shortened_by_the_model_keeping_its_ending(room):
    """Trimming alone cut the punchline off a live qwen2.5:7b scene; the model is asked to shorten first."""
    slug = await _ready(room, episode_count=1, episode_minutes=0.5)
    original = room.fake.__call__
    asks = []

    async def long_then_short(*, system, user, model, images=None):
        if system.startswith("[stage:scene]"):
            words = int(_re.search(r"Words: (\d+)", user).group(1))
            asks.append(user)
            if "Shorten this scene" in user:
                assert "Word five." in user  # the long draft is passed back
                return _json.dumps({"text": " ".join(["short"] * (words - 3)) + " THE PUNCHLINE."})
            return _json.dumps({"text": " ".join(["Word five."] * (words * 5 // 2))})
        return await original(system=system, user=user, model=model, images=images)

    room.llm.chat_fn = long_then_short
    await room.generate_episodes(slug)
    md, meta = room.store.read_episode(slug, 1)
    assert len(asks) == 2
    assert md.rstrip().endswith("THE PUNCHLINE.")
    assert meta["checks"]["length_ok"]


async def test_overlong_pilot_is_shortened_then_capped(room):
    """The 60 s pilot must stay near 156 words even when the model writes far more."""
    from app.writers.checks import check_episode

    slug = await _ready(room, episode_count=1)
    original = room.fake.__call__
    pilot_asks = []

    async def long_pilot(*, system, user, model, images=None):
        if system.startswith("[stage:pilot]"):
            pilot_asks.append(user)
            body = " ".join(["Word five."] * 300)  # 600 words per scene, twice
            return _json.dumps({"title": "Pilot", "scenes": [{"title": "A", "text": body}, {"title": "B", "text": body + " END."}]})
        return await original(system=system, user=user, model=model, images=images)

    room.llm.chat_fn = long_pilot
    pilot = await room.generate_pilot(slug)
    assert len(pilot_asks) == 2 and "Shorten this pilot" in pilot_asks[1]
    words = check_episode(pilot, target=156, serial=False, ending="")["words"]
    assert words <= 180, words
    assert pilot.count("\n## ") == 2
