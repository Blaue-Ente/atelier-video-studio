# Singers and singing-shot modes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A library of singers (characters with a singer flag). A music video can be sung by one constant singer, in
three modes (mixed / singing / story), chosen in Atelier and in MeloForge's "Клип в Atelier" form.

**Architecture:**
- The singer is a character profile flag (`singer`, `voice`). The sing shots' stills pass `character_id`, so the
  image service adds the description and the reference portraits.
- `sing_mode` decides how many lines `mark_singing` gets.
- MeloForge proxies Atelier's singer and lip-sync lists and passes three fields through.

**Tech Stack:** Python 3.11 / FastAPI / pytest (both apps); vanilla JS (Atelier UI); React + Vite + TS (MeloForge UI).

**Spec:** `docs/superpowers/specs/2026-12-03-singer-modes-design.md`

## Global Constraints

- Tests never touch the network. MeloForge tests run from `Music/backend` with `PYTHONPATH=.`.
- No paid calls: real lip-sync or a real clip only with the owner's go-ahead.
- UI copy is Bulgarian.
- `sing_mode` ∈ `mixed|singing|story`, default `mixed`.
- `singer_id` pattern `^[a-z0-9-]{1,80}$` (MeloForge).
- Branches: Atelier `feat/singers` (push to remote `github`), MeloForge `feat/singer-modes`.
- Commit, push and PR only with the owner's go-ahead.

## Review Focus

1. A singer deleted after the clip was created: confirm must not crash. The still falls back to no `character_id`.
2. `sing_mode=singing` with no lip-sync model: no sing shots, and a warning says why.
3. `story` with a lip-sync model set: the estimate has no lip-sync row.
4. A singer with zero reference portraits: still works, by description only.
5. MeloForge with Atelier down: the singer and lip-sync menus show "Atelier не работи." and the form still estimates
   without them.

---

### Task 1: Singer flag and `/api/singers` (Atelier)

**Files:**
- Modify: `app/server.py` (next to `/api/characters`)
- Modify: `app/consistency.py`
- Test: `tests/test_singers.py` (new)

**Interfaces:**
- Produces:
  - `ConsistencyStore.list_singers() -> list[ConsistencyEntity]`, the characters whose `profile.get("singer") is True`;
  - `ConsistencyStore.get_singer(entity_id) -> ConsistencyEntity`, raising `ValidationFailed("Няма такъв певец.")`
    when the id is missing or not a singer;
  - `GET /api/singers` → `{"singers": [{id, name, voice, description, portrait_url, has_refs}]}`.
    `portrait_url` is the existing character image URL scheme, or None.

- [ ] Tests:
  - `test_list_singers_only_flagged`: save 2 characters, one with `profile={"singer": True, "voice": "female"}`
    → one result, voice female;
  - `test_get_singer_refuses_plain_character`: raises `ValidationFailed`;
  - `test_api_singers`: uses the `client` fixture → 200, one entry, `has_refs` False.
- [ ] Run them and watch them fail; implement; run them and watch them pass.

### Task 2: Options, planning and pictures (Atelier musicvideo)

**Files:**
- Modify: `app/musicvideo/service.py` (`_options`, `create`, still payload in `_run_steps`)
- Modify: `app/musicvideo/script.py` (`brief`, `write_script`, `full_prompt`, SYSTEM rule)
- Modify: `app/musicvideo/cli.py` (`--sing-mode`, `--singer`)
- Test: `tests/test_musicvideo.py`

**Interfaces:**
- Consumes: `get_singer` (Task 1).
- Produces:
  - options keys `sing_mode` and `singer_id` (str, "" when none);
  - `write_script(..., notes="", singer: dict | None = None)` with `singer = {"name", "voice", "look"}`;
  - `script["singer"]`, the same dict or absent;
  - in `full_prompt`, a sing shot with `script["singer"]` has no cast look and no "singer is one of" clause.
    The look comes from the character.

- [ ] Tests:
  - `test_sing_mode_validation`: `sing_mode="loud"` → `ValidationFailed`; an unknown singer → `ValidationFailed`.
  - `test_story_mode_sings_nothing`: create with a lip-sync model and `sing_mode="story"` → no sing shots, no
    `lip-sync` row in the breakdown.
  - `test_singing_mode_sings_every_long_line`: `mark_singing` gets the count of lines ≥ 1.2 s. Through `create` with
    vocals (as in `test_lipsync_is_estimated…`) → sing shots > the `lipsync_max=1` given.
  - `test_singing_without_model_warns`: `sing_mode="singing"`, no model → 0 sing shots and a warning containing
    "модел".
  - `test_sing_stills_use_the_singer`:
    - a singer with a description and a fake image provider; confirm;
    - the submitted request for sing shots has `character_id == singer id` and a negative without "clones";
    - story shots have `character_id` None.
  - `test_deleted_singer_falls_back`: delete the singer between create and confirm → done, the sing stills have no
    `character_id`.
  - `test_writer_brief_names_the_singer`:
    - the `FakeLLM` brief JSON has `song.singer.look`;
    - `full_prompt` of a sing shot has no "one of:".
- [ ] Watch them fail, implement, watch them pass, run the whole `tests/test_musicvideo.py`.

### Task 3: Atelier UI

**Files:**
- Modify: `app/static/index.html`
- Modify: `app/static/clip.js`
- Modify: the characters script (whichever builds `#character-form`)
- Verify: in the browser.

- [ ] Hero form:
  - a "Певец/певица" checkbox `#ch_singer` and a voice select `#ch_voice` (мъжки/женски);
  - both saved into `profile`, keeping the other profile keys;
  - list badge "🎤".
- [ ] Music video form:
  - `#mv_sing_mode` (Смесено / Само пеене / Само история);
  - `#mv_singer` (Без постоянен певец + `/api/singers`);
  - `#mv_lipsync_max` shown only for mixed;
  - both sent in the create body.
- [ ] Check in the browser:
  - make a singer;
  - see the singer in the clip form;
  - the create request body carries both fields (estimate only, nothing paid).
- [ ] Full Atelier suite and ruff.

### Task 4: MeloForge pass-through and proxies

**Files:**
- Modify: `backend/app/schemas.py` (`AtelierVideoRequest`)
- Modify: `backend/app/services/atelier.py` (`singers()`, `lipsync_models()`)
- Modify: `backend/app/main.py` (two GET routes, pass fields)
- Test: the existing Atelier proxy test file in `backend/tests`

- [ ] Tests:
  - the create payload sent to a fake Atelier client contains `sing_mode`, `singer_id` and `lipsync_model`;
  - `GET /api/v1/atelier/singers` and `/lipsync-models` relay the lists and give 503 when Atelier is down.
- [ ] Watch them fail, implement, watch them pass; full backend suite.

### Task 5: MeloForge form

**Files:**
- Modify: `frontend/src/VideoPage.tsx`

- [ ] For kind atelier and not `localOnly`, three selects:
  - mode;
  - singer;
  - lip-sync model ("име · $x.xx за 5 s", only available ones, plus "Без пеене", which sets mode story).
- [ ] They are added to the stale-estimate settings key and to `atelierBody()`.
- [ ] `npm run build`, then check in the browser on the dev server (meloforge-dev) with Atelier running: the menus
  fill and the estimate body carries the fields.
