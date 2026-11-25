# Series Writers Room Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Write whole series (bible → season outline → 60 s pilot → episodes) from one idea, in serial or episodic mode and a chosen writing format, then hand each script to Montage. The same engine runs from a "Сценарий" tab and from a CLI that an agent can drive.

**Architecture:** New package `app/writers/` with its own data folder `data/series/<slug>/`. It reuses `JsonLLM` (OpenRouter or `ollama:` local), `ConsistencyStore` (cast) and `MontageService` (export). Generation runs as one asyncio task per series inside the server, saving after every step so it can resume.

**Tech Stack:** Python 3.12, FastAPI, pydantic v2, PyYAML, pytest (+ pytest-asyncio), vanilla JS.

**Spec:** `docs/superpowers/specs/2026-11-25-series-writers-room-design.md`

## Global Constraints

- Narration rate: `WPS = 2.6` from `app/hook.py`; target words = `round(minutes * 60 * 2.6)`. Pilot = 60 s → 156 words.
- `episode_count` 1–30; `episode_minutes` 0.5–60; `language` default `"English"`.
- Default `writer_model` = `"x-ai/grok-4-fast"` (`app.llm.DEFAULT_STORYBOARD_MODEL`); any `ollama:` model runs locally.
- Temperatures: 0.5 for bible / outline / scene plan / summary; 0.8 for scene text.
- No single LLM call writes a whole episode; episodes are written scene by scene.
- Episode scripts use the `scriptsplit` format: `# Title` then `## Scene title` blocks.
- Hand-edited episodes (`edited: true`) are never overwritten unless that exact episode is regenerated.
- The writers room never generates images or video.
- UI copy is Bulgarian; code and identifiers are English.

## Review Focus

- Cyrillic title ("Мо и Пип") → slug `mo-i-pip`, no crash; duplicate title → `-2`. (Task 2)
- The model returns more or fewer episodes than asked → extra ones trimmed; fewer → one retry, then a clear error. (Task 4)
- "Generate episodes" after a hand edit → the edited episode stays as it is. (Task 5)
- Server restarted mid-run → series shows `interrupted`, "continue" skips finished episodes. (Task 6)
- Ollama is down or the model returns broken JSON mid-season → `progress.state = "error"` with a message; finished episodes are kept. (Task 5)

---

### Task 1: Writing formats

**Files:**
- Create: `app/writers/__init__.py`, `app/writers/formats.py`
- Create: `config/writing_formats/{horror-narration,true-story,micro-series,sitcom-shorts,explainer,history-pov,sleep-story}.yaml`
- Test: `tests/test_writers.py`

**Interfaces:**
- Produces: `WritingFormat` (pydantic: `id, name, description, default_mode: Literal["serial","episodic"], minutes: dict(min,max,default), pov, hook, structure, pacing, ending, do: list[str], dont: list[str]`); `list_formats(paths: Paths) -> list[WritingFormat]`; `get_format(paths: Paths, format_id: str) -> WritingFormat` (404 `AtelierError` code `not_found` if missing).

- [ ] **Step 1: Write failing tests**
  - `test_builtin_formats_load`: the 7 ids are present; `sitcom-shorts.default_mode == "episodic"`; `horror-narration.default_mode == "serial"`.
  - `test_user_format_overrides_builtin`: writing `data/writing_formats/explainer.yaml` with `name: Mine` makes `get_format(paths, "explainer").name == "Mine"`.
  - `test_unknown_format_404`.
- [ ] **Step 2:** `pytest tests/test_writers.py -k format -v` → FAIL (import error).
- [ ] **Step 3:** Implement. Built-in files come from `paths.root / "config" / "writing_formats"`; user files come from `paths.data_dir / "writing_formats"`. A user file with the same `id` replaces the built-in one. Write the 7 YAML files with the minute ranges from the spec table and concrete `hook`/`structure`/`ending`/`do`/`dont` guidance in English.
- [ ] **Step 4:** Tests pass.
- [ ] **Step 5:** Commit `feat(writers): writing format presets`.

### Task 2: Series store and schemas

**Files:**
- Create: `app/writers/models.py`, `app/writers/store.py`
- Modify: `app/paths.py` (add `series_dir = data_dir / "series"`, created in `ensure()`)
- Test: `tests/test_writers.py`

**Interfaces:**
- Produces (`models.py`, pydantic, `extra="ignore"`, `coerce_numbers_to_str=True` on text models):
  - `SeriesSettings`: `slug, title, idea, mode, format_id, episode_count, episode_minutes, language="English", cast: list[str], extra_cast="", style_id: str|None, writer_model, feedback: list[str], pilot: dict(status="none", notes=""), progress: dict(state="idle", stage="", done=0, total=0, message=""), created_at, updated_at`. Validators clamp `episode_count` to 1–30 and `episode_minutes` to 0.5–60.
  - `BibleCharacter(name, role="", want="", need="", flaw="", voice="", catchphrases: list[str], never: list[str], look="", arc="", character_id: str|None)`.
  - `Bible(logline, world="", tone="", themes: list[str], rules: list[str], locations: list[str], characters: list[BibleCharacter], running_gags: list[str])`.
  - `OutlineEpisode(number: int, title, logline, a_plot="", b_plot="", beats: list[str], ending="", characters: list[str], act="")`; `Outline(season_arc="", episodes: list[OutlineEpisode])`.
  - `ScenePlanItem(title, goal, words: int)`; `ScenePlan(scenes: list[ScenePlanItem])`; `SceneText(text)`; `EpisodeSummary(summary, changes: list[str])`; `PilotScript(scenes: list[dict(title,text)])`.
- Produces (`store.py`): `series_slug(title: str, taken: set[str]) -> str`; `SeriesStore(paths)` with `create(payload: dict, *, default_model: str) -> SeriesSettings`, `list() -> list[dict]`, `load(slug) -> SeriesSettings`, `save(s: SeriesSettings) -> SeriesSettings`, `delete(slug)`, `read_bible(slug) -> Bible|None`, `write_bible(slug, Bible)`, `read_outline/write_outline`, `read_pilot(slug) -> str`, `write_pilot(slug, md)`, `read_episode(slug, n) -> tuple[str, dict]|None`, `write_episode(slug, n, md: str, meta: dict)`, `episode_numbers(slug) -> list[int]`. Episode files are `episodes/e{n:02d}.md` / `.json`.

- [ ] **Step 1: Failing tests**
  - `test_slug_transliterates_cyrillic`: `series_slug("Мо и Пип", set()) == "mo-i-pip"`; `series_slug("Мо и Пип", {"mo-i-pip"}) == "mo-i-pip-2"`; `series_slug("!!!", set()) == "series-1"`.
  - `test_create_and_reload_series`: create with title "After the Shutdown", `episode_count=40` → loads back with 30; `writer_model` equals the passed default when none is given.
  - `test_episode_roundtrip`: `write_episode(slug, 2, "# T\n\n## A\n\ntext", {"edited": True})` → `read_episode` returns the same; `episode_numbers == [2]`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. Transliteration uses a fixed Bulgarian table (а→a … щ→sht, ъ→a, ь→y, ю→yu, я→ya), then the same slug rules as `app.projects.slugify`, cut to 60 characters. `list()` returns `{slug, title, mode, format_id, episode_count, episode_minutes, progress, pilot, updated_at}`.
- [ ] **Step 4:** Pass.
- [ ] **Step 5:** Commit `feat(writers): series store`.

### Task 3: Craft prompts and checks

**Files:**
- Create: `app/writers/craft.py`, `app/writers/checks.py`
- Test: `tests/test_writers.py`

**Interfaces:**
- Produces: `target_words(minutes: float) -> int`; `PRINCIPLES: str` (spec §3, English); `system_prompt(stage: str, fmt: WritingFormat, mode: str, feedback: list[str], language: str) -> str`. The first line is always `[stage:<stage>]`, where stage ∈ `bible|outline|pilot|scene_plan|scene|summary` (tests route fake LLMs on it). The prompt includes the format fields, mode rules (serial three-act distribution / episodic standalone rules) and, when there is feedback, a block headed `Producer notes (mandatory):`. It ends with the JSON shape for that stage.
- Produces: `check_episode(md: str, *, target: int, serial: bool, ending: str) -> dict` with keys `words, seconds, length_ok (±20%), no_greeting (hook.GREETING over first 30 words), no_empty_scene, has_ending (True when not serial)`.

- [ ] **Step 1: Failing tests**
  - `test_target_words`: `target_words(1) == 156`, `target_words(12) == 1872`.
  - `test_prompt_carries_stage_mode_and_feedback`: the serial prompt contains `[stage:outline]` and `25%`; the episodic prompt contains `standalone`; `feedback=["less gore"]` puts `less gore` after `Producer notes (mandatory):`.
  - `test_check_episode_flags_greeting_and_length`.
- [ ] **Step 2–4:** Fail → implement → pass.
- [ ] **Step 5:** Commit `feat(writers): craft prompts and episode checks`.

### Task 4: Engine — bible, outline, pilot

**Files:**
- Create: `app/writers/engine.py`
- Test: `tests/test_writers.py` (fixture `writers_rt` = `montage_runtime` with `rt.montage.llm.chat_fn = FakeWriterLLM()`)

**Interfaces:**
- Consumes: Tasks 1–3; `JsonLLM.complete(model=, system=, user=, schema=, temperature=, retries=1)`; `ConsistencyStore.get_character`.
- Produces: `WritersRoom(paths, store: SeriesStore, llm: JsonLLM, consistency: ConsistencyStore)` with async `generate_bible(slug) -> Bible`, `generate_outline(slug) -> Outline`, `generate_pilot(slug) -> str`. Each saves its result, raises `ValidationFailed` ("Първо генерирай …") when the earlier stage is missing, and raises `ValidationFailed` when the model returns nothing valid. When the pilot is regenerated, `pilot.status` becomes `"pending"`.
- Test helper `FakeWriterLLM` (in `tests/test_writers.py`): async `__call__(*, system, user, model, images)` routes on the `[stage:x]` line, records `(stage, user)` in `self.calls`, and returns canned JSON. `self.outline_count` controls how many episodes the outline returns.

- [ ] **Step 1: Failing tests**
  - `test_bible_uses_catalog_cast`: a catalog character "Pip" passed in `cast` → its name and description appear in the bible user prompt; the saved bible has a character with `character_id == "pip"`.
  - `test_outline_trims_extra_episodes`: `episode_count=3`, fake returns 5 → saved outline has 3, numbered 1..3.
  - `test_outline_too_few_retries_then_fails`: fake always returns 2 for 3 → `ValidationFailed`; 2 outline calls were made.
  - `test_outline_requires_bible`.
  - `test_pilot_is_markdown_scenes_and_pending`: result starts with `# ` and has `## ` scenes; `split_script(result)` gives ≥ 1 scene; status `pending`.
- [ ] **Step 2–4:** Fail → implement → pass. The outline makes one retry with a user note "Return exactly N episodes" when there are too few.
- [ ] **Step 5:** Commit `feat(writers): bible, outline and pilot generation`.

### Task 5: Engine — episodes

**Files:**
- Modify: `app/writers/engine.py`
- Test: `tests/test_writers.py`

**Interfaces:**
- Produces: async `generate_episodes(slug, numbers: list[int]|None = None, regenerate: bool = False, progress: Callable[[str,int,int,str],None]|None = None) -> list[int]` (the numbers written); async `run(slug, stage: str, numbers=None, regenerate=False, progress=None)` where `stage="all"` runs the missing stages in order (bible, outline, pilot, episodes).
- Per episode: one `scene_plan` call, then one `scene` call per planned scene (with the previous scene's last ~120 words), then one `summary` call. The result is written with `meta = {summary, changes, words, seconds, checks, edited: False, title}`.
- Serial mode passes earlier episodes' summaries to `scene_plan`; episodic mode passes none.
- An episode is skipped when it exists and `regenerate` is false. An episode with `edited: True` is skipped unless `regenerate` is true **and** `numbers` names it explicitly.
- On an LLM exception mid-season: already-written episodes stay, and the exception propagates.

- [ ] **Step 1: Failing tests**
  - `test_episodes_written_scene_by_scene`: 2 episodes, fake plan with 3 scenes → per episode 1 scene_plan + 3 scene + 1 summary calls; files `e01.md`/`e02.md` split into 3 scenes.
  - `test_serial_passes_previous_summaries`: the e02 scene_plan user prompt contains e01's summary; in episodic mode it does not.
  - `test_edited_episode_not_overwritten`: mark e01 edited, run `generate_episodes(slug, regenerate=True)` → e01 text unchanged; `generate_episodes(slug, [1], regenerate=True)` → changed.
  - `test_failure_keeps_finished_episodes`: fake raises `ProviderError` on e02's scene call → `e01.md` exists, the error propagates.
  - `test_run_all_from_scratch`: `run(slug, "all")` produces bible, outline, pilot and all episodes.
- [ ] **Step 2–4:** Fail → implement → pass.
- [ ] **Step 5:** Commit `feat(writers): scene-by-scene episode writing`.

### Task 6: Background runner, export, runtime wiring

**Files:**
- Create: `app/writers/runner.py`, `app/writers/export.py`
- Modify: `app/runtime.py` (fields `series: SeriesStore`, `writers: WritersRoom`, `series_runner: SeriesRunner`), `app/settings_store.py` (`writer_model: str = "x-ai/grok-4-fast"`)
- Test: `tests/test_writers.py`

**Interfaces:**
- Produces: `SeriesRunner(store, room)` with `start(slug, stage, numbers=None, regenerate=False) -> dict` (progress; raises `AtelierError(code="busy", status_code=409)` if running), `is_running(slug) -> bool`, async `wait(slug)` (tests), `mark_interrupted(slug)` (called by `store.load` users: a series with `state == "running"` and no live task becomes `interrupted`). Progress is written to `series.json` on every step; errors become `state="error", message=str(exc)`.
- Produces: `export_pilot(rt_montage: MontageService, store, slug, *, overwrite=False) -> str` and `export_episode(rt_montage, store, slug, number, *, overwrite=False) -> str` (project names `<slug>-pilot` / `<slug>-e01`). They raise `AtelierError(code="exists", status_code=409)` when the project exists and `overwrite` is false. They call `split_into_project`, set `style_id` and `aspect`, and `lock_hero` the first `cast` id that exists in the catalog.

- [ ] **Step 1: Failing tests**
  - `test_runner_rejects_second_start` (409) and `test_runner_reports_done`.
  - `test_running_without_task_becomes_interrupted`: save `progress.state="running"` → `runner.status(slug)["state"] == "interrupted"`.
  - `test_runner_error_state_on_failure`.
  - `test_export_episode_creates_project_with_hero_and_style`: project `<slug>-e01` exists with ≥ 1 scene, `style_id` = the series style, `character_id` = the cast hero; a second export without overwrite → 409.
- [ ] **Step 2–4:** Fail → implement → pass.
- [ ] **Step 5:** Commit `feat(writers): background runner and export to montage`.

### Task 7: HTTP API

**Files:**
- Modify: `app/server.py`
- Test: `tests/test_writers_api.py`

**Interfaces:**
- Consumes: Task 6 runtime fields. Endpoints exactly as spec §8. `POST /api/series` uses `settings.writer_model` when `writer_model` is empty and validates `format_id` (404). `GET /api/series/{slug}` returns `{series, bible, outline, pilot, episodes: [{number, title, words, seconds, checks, edited, script}]}`. `PUT /api/series/{slug}` accepts `bible`/`outline` as objects or YAML strings (a YAML error → 400 "Невалиден YAML: …").

- [ ] **Step 1: Failing tests** (`montage_client` + fake LLM)
  - create → generate `all` → poll `GET` until `done` → 3 episodes present.
  - second generate while running → 409.
  - `PUT /episodes/1` marks edited; `pilot/review` reject with notes → `feedback` contains notes, status `rejected`.
  - `export` episode → `GET /api/projects/<slug>-e01` 200.
  - `GET /api/writing-formats` lists 7.
  - `PUT` with bad YAML → 400.
- [ ] **Step 2–4:** Fail → implement → pass.
- [ ] **Step 5:** Commit `feat(writers): series API`.

### Task 8: CLI and agent guide

**Files:**
- Modify: `app/cli.py`
- Create: `docs/writers-room-agent.md`
- Test: `tests/test_writers_api.py`

**Interfaces:**
- Commands exactly as spec §9 under `series` (nested subparsers `formats|new|list|show|generate|pilot-review|export`). `generate` runs inline (no runner) and prints progress lines `stage done/total` to stderr; `--json` prints the final `show` payload.

- [ ] **Step 1: Failing test** `test_cli_series_flow`: with `build_runtime` monkeypatched to the test runtime, `main(["series","new",...,"--json"])` returns 0 and prints a slug; `series generate SLUG --stage all` → 0; `series show SLUG --json` lists the episodes.
- [ ] **Step 2–4:** Fail → implement → pass. Write the agent guide: order of commands, stop after the pilot for human approval, then export.
- [ ] **Step 5:** Commit `feat(writers): series CLI and agent guide`.

### Task 9: "Сценарий" tab

**Files:**
- Create: `app/static/series.js`
- Modify: `app/static/index.html` (tab button between Проекти and Герои; `<section id="view-series">`; `<script src="/static/series.js">` after app.js; a `writer_model` field in Settings), `app/static/app.js` (`showTab` calls `loadSeries()`; settings save/load include `writer_model`), `app/static/styles.css`

- [ ] **Step 1:** Build the layout from spec §11: series list + "Нова серия" form (the format select shows its description and fills the default mode and minutes), a 5-step stepper, panels for bible/outline (read view + YAML edit), pilot (edit, regenerate, „Пилот към Монтаж“, approve / reject with notes), episodes (list with checks, edit, regenerate one, generate all, „Създай проект“), and a progress bar polling every 2 s while `running`. An export 409 asks `confirm()` and retries with `overwrite`.
- [ ] **Step 2:** Manual check in the browser pane: create a series with a stubbed or real model, see the stages fill, export a pilot, and the Montage tab opens with the project.
- [ ] **Step 3:** Commit `feat(writers): Сценарий tab`.

### Task 10: Docs and full suite

- [ ] Add a short "Сценарийна стая" section to `README.md` and an entry to `CHANGELOG.md`.
- [ ] `pytest -q` → all pass.
- [ ] Commit `docs: writers room`.
