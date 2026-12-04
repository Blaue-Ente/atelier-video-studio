# Character Consistency Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every cast member of a series keeps the same face and body in every still, also when two or three share a shot, by tagging reference views per character, listing who is in each beat, and sending one matching reference per visible character to the image model.

**Architecture:** Character profiles gain `identity`, `outfits` and per-image `views`. A Montage project gets a frozen `cast`; each beat gets a `cast` list (id, view, outfit, position) filled by the storyboard LLM with a deterministic fallback. A new pure module picks one image per visible character (plus the location still) within the model's `max_input_images` and writes a prompt that numbers the images. The local ComfyUI provider chains all references through `ReferenceLatent`. Later phases add candidates per still, a per-beat cloud fallback, view generation and camera continuity.

**Tech Stack:** Python 3.11, FastAPI, dataclasses, PyYAML, pytest (asyncio), vanilla JS UI (`app/static/app.js`), local ComfyUI with FLUX.2 klein 4B.

**Spec:** `docs/superpowers/specs/2026-12-04-character-consistency-design.md`

## Global Constraints

- Tests never touch the network; `tests/conftest.py` already refuses real calls. No test starts ComfyUI.
- No paid call without the usual estimate → confirm (Montage `confirm=true`, `/api/...` `confirm`).
- UI copy is Bulgarian. Prompts for image models are English. `identity` text is English.
- Old data must load: an untagged image is view `any`, outfit `default`. Existing single-hero projects keep their behaviour.
- Views are exactly: `front`, `three_quarter`, `side`, `back`, `closeup`, `any`.
- One image per character per still; when over the limit the location still is dropped first.
- `max_input_images` absent means 4; ComfyUI `flux2-klein-4b` declares 2 until three are measured.
- Scale per reference in ComfyUI: 0.5 MP each with two or more references, 1.0 MP for one.
- Default candidates: 2 for beats with cast, 1 otherwise; allowed 1–3.
- Run tests with `.venv/Scripts/python.exe -m pytest <path> -q -p no:cacheprovider` from the Atelier folder; run the full suite at the end of every task.
- Work on branch `feat/character-consistency`. Commit, push and PR only with the owner's go-ahead: each "Commit" step below is prepared (files staged, message written) and run when the owner has said so.

## Review Focus

1. **Legacy hero project** (`character_id` set, `cast` empty, beat `subject` names the hero): the still still gets the hero's images and the `[Character: …]` prompt exactly as today. Test in Task 7.
2. **Legacy character** (images, no `views`/`identity`): every image reads as `any`/`default`, identity falls back to `description`, and the picker still returns one image. Test in Task 1 and Task 5.
3. **Removing a tagged image**: `views` entries after the removed index shift down; none points past the end. Test in Task 1.
4. **Beat cast naming an id that is not in the project cast, a deleted character, or an unknown view** (LLM output): the entry is dropped or normalised, the beat gets flag `cast_unknown`, nothing raises. Test in Task 4.
5. **More visible characters than the model limit** (three on klein, limit 2): location dropped first, third character described by text only, flag `refs_trimmed`. Test in Task 5.

---

## Phase 1 — Character model, tagging, import

### Task 1: Tagged views on a character

**Files:**
- Create: `app/character_views.py`
- Modify: `app/consistency.py` (`add_image`, `remove_image`, `_save` keeps new profile keys)
- Test: `tests/test_character_views.py`

**Interfaces:**
- Produces:
  - `VIEWS: tuple[str, ...] = ("front", "three_quarter", "side", "back", "closeup", "any")`
  - `view_entries(entity: ConsistencyEntity) -> list[dict]`: one `{"index", "view", "outfit"}` per image path, in index order; missing entries are `any`/`default`; entries with an index out of range are ignored.
  - `identity_text(entity) -> str`: `profile["identity"]` or `entity.description`.
  - `outfit_text(entity, outfit: str) -> str`: `profile["outfits"].get(outfit, "")`.
  - `view_from_filename(name: str) -> str | None`: `01_front_a.png`→`front`, `02_three_quarter`→`three_quarter`, `03_side`→`side`, `04_back`→`back`, `05_head`/`closeup`→`closeup`; else `None`.
  - `ConsistencyStore.add_image(kind, entity_id, data_url, *, view: str | None = None, outfit: str | None = None) -> ConsistencyEntity`: records a views entry when either is given (unknown view → `ValidationFailed("Непознат изглед.")`).
  - `ConsistencyStore.tag_image(kind, entity_id, index, *, view, outfit) -> ConsistencyEntity`.

- [ ] **Step 1: Write the failing tests**

```python
def test_untagged_images_are_any_default(store_with_character):  # 2 images, no views
    entity = store_with_character.get_character("axiom")
    assert view_entries(entity) == [
        {"index": 0, "view": "any", "outfit": "default"},
        {"index": 1, "view": "any", "outfit": "default"},
    ]

def test_add_image_records_view_and_outfit(store_with_character):
    e = store_with_character.add_image("character", "axiom", PNG_URL, view="side", outfit="apron")
    assert view_entries(e)[-1] == {"index": 2, "view": "side", "outfit": "apron"}

def test_unknown_view_is_refused(store_with_character):
    with pytest.raises(ValidationFailed):
        store_with_character.add_image("character", "axiom", PNG_URL, view="profile")

def test_removing_an_image_shifts_later_views(store_with_character):
    store_with_character.tag_image("character", "axiom", 1, view="back", outfit="default")
    e = store_with_character.remove_image("character", "axiom", 0)
    assert view_entries(e) == [{"index": 0, "view": "back", "outfit": "default"}]

def test_identity_falls_back_to_description(store_with_character):
    assert identity_text(store_with_character.get_character("axiom")) == "grey robot"  # fixture description

def test_saving_profile_keeps_identity_and_outfits(store_with_character):
    store_with_character.save_character({"id": "axiom", "name": "AXIOM",
        "profile": {"identity": "one amber lens", "outfits": {"apron": "checked apron"}}})
    e = store_with_character.get_character("axiom")
    assert identity_text(e) == "one amber lens" and outfit_text(e, "apron") == "checked apron"

@pytest.mark.parametrize("name,view", [("01_front_a.png", "front"), ("02_three_quarter.png", "three_quarter"),
    ("03_side.png", "side"), ("04_back.png", "back"), ("05_head.png", "closeup"), ("06_mug.png", None)])
def test_view_from_filename(name, view):
    assert view_from_filename(name) == view
```

- [ ] **Step 2: Run to verify they fail** — `pytest tests/test_character_views.py` → FAIL (`ModuleNotFoundError: app.character_views`).
- [ ] **Step 3: Implement** `app/character_views.py` and the `ConsistencyStore` changes. Views live in `profile["views"]`; `remove_image` drops the entry with that index and decrements higher ones; `_save` must not drop `identity`, `outfits`, `views` when the payload's profile omits them (merge onto the existing profile).
- [ ] **Step 4: Run to verify they pass**, then the full suite.
- [ ] **Step 5: Commit** — `git add app/character_views.py app/consistency.py tests/test_character_views.py` · `feat(characters): tag reference images with view and outfit`

### Task 2: Import CLI, tagging API and UI

**Files:**
- Modify: `app/cli.py` (new `character` subparser), `app/server.py` (tag route), `app/static/app.js` (character page)
- Test: `tests/test_cli.py`, `tests/test_api.py`

**Interfaces:**
- Consumes: Task 1 (`add_image(..., view, outfit)`, `tag_image`, `view_from_filename`, `VIEWS`).
- Produces:
  - CLI `python -m app character import <id> <files…> [--view V] [--outfit O]`: `--view` wins; otherwise `view_from_filename`, else `any`. Prints one line per file: `<file> → <view>/<outfit>`. Unknown id → exit code 2 with `Няма такъв герой: <id>`.
  - CLI `python -m app character views <id>`: prints the tagged list.
  - `PATCH /api/characters/{character_id}/images/{index}` body `{view, outfit}` → `{"character": entity.to_dict()}`.
  - `POST /api/characters/{id}/references` (existing) accepts optional `view` and `outfit` applied to every added asset.
  - UI: under each reference image of a character, two selects (view from `VIEWS` with Bulgarian labels: Отпред, Три четвърти, Профил, Гръб, Отблизо, Без значение; outfit from the character's `outfits` plus "default") that call the PATCH route; an "Облекла" editor (name + English text) and an "Идентичност (EN)" textarea saved through the existing character save.

- [ ] **Step 1: Write the failing tests**

```python
def test_character_import_maps_file_names(tmp_path, cli_runtime):   # character "axiom" exists
    for n in ("01_front_a.png", "04_back.png", "06_mug.png"):
        (tmp_path / n).write_bytes(PNG)
    code, out = run_cli(["character", "import", "axiom", *sorted(map(str, tmp_path.iterdir()))])
    assert code == 0
    views = [e["view"] for e in view_entries(cli_runtime.consistency.get_character("axiom"))]
    assert views == ["front", "back", "any"]

def test_character_import_view_flag_wins(...):  # --view side on 01_front_a.png → "side"
def test_character_import_unknown_id_exits_2(...):

def test_tag_image_route(client, character_with_two_images):
    r = client.patch("/api/characters/axiom/images/1", json={"view": "back", "outfit": "default"})
    assert r.status_code == 200 and r.json()["character"]["profile"]["views"][-1]["view"] == "back"

def test_tag_image_route_refuses_unknown_view(client, character_with_two_images):  # 400
```

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** the subparser (follow the existing subparser style in `cli.py`), the route next to the other `/api/characters` routes, and the UI controls.
- [ ] **Step 4: Run to verify they pass**, then the full suite. Open the UI (`python -m app serve`), tag one image, reload, see the tag kept.
- [ ] **Step 5: Import AXIOM and WREN** (local, free; confirm the character ids with the owner first): `python -m app character import axiom "<Before the Shutdown>/03 AXIOM домашен робот/AXIOM референция/"0[1-5]_*.png` and the same for WREN from `04 WREN/WREN референция/`. Fill `identity` for both from `tools/axiom_ref.py` / `wren_ref.py` prompts. Show the owner the `character views` output.
- [ ] **Step 6: Commit** — `feat(characters): import and tag reference views`

---

## Phase 2 — Project cast and per-beat cast

### Task 3: Project cast, frozen per member

**Files:**
- Modify: `app/projects.py` (`MontageProject.cast`, `ProjectStore.cast_dir/lock_cast_member/unlock_cast_member/cast_summary`), `app/consistency.py` (`resolve_character`), `app/montage.py` (`set_cast`, `effective_cast`), `app/writers/export.py`, `app/server.py`, `app/static/app.js`
- Test: `tests/test_project_cast.py`

**Interfaces:**
- Produces:
  - `MontageProject.cast: list[str] = field(default_factory=list)`.
  - `ProjectStore.cast_dir(name, character_id) -> Path` = `projects/<slug>/cast/<id>/`; `lock_cast_member(name, character_id, source_folder)` (copytree, replaces); `unlock_cast_member(name, character_id)`; `cast_summary(name) -> list[dict]` (id, name, image count, views).
  - `ConsistencyStore.resolve_character(character_id, project)`: order `cast/<id>` → `hero/` when its id matches → live character.
  - `MontageService.effective_cast(project) -> list[str]`: `project.cast` if non-empty, else `[character_id]` when `_character_id(project)` is set, else `[]`.
  - `MontageService.set_cast(name, ids: list[str]) -> MontageProject`: freezes each new member, unfreezes removed ones, keeps order; unknown id → `ValidationFailed("Няма такъв герой: …")`. `character_id` stays as is (still the hero).
  - `GET/PUT /api/projects/{name}/cast` (`PUT` body `{"cast": [...], "confirm": bool}`; without confirm returns a preview like `/hero`).
  - `writers/export._export` calls `set_cast(name, [ids that exist])` and keeps `lock_hero` for the first one.

- [ ] **Step 1: Write the failing tests**

```python
def test_old_project_without_cast_loads(montage_runtime):        # file without "cast" key
    assert montage_runtime.montage.store.load("old").cast == []

def test_effective_cast_falls_back_to_hero(montage_runtime, hero_project):
    assert montage_runtime.montage.effective_cast(hero_project) == ["axiom"]

def test_set_cast_freezes_each_member(montage_runtime, two_characters):
    p = montage_runtime.montage.set_cast("ep1", ["axiom", "wren"])
    assert p.cast == ["axiom", "wren"]
    assert (montage_runtime.montage.store.cast_dir("ep1", "wren") / "meta.yaml").is_file()

def test_frozen_member_does_not_change_with_the_library(...):   # edit live wren description → resolve_character(..., "ep1") keeps the old one
def test_removing_a_member_unfreezes_it(...):
def test_export_passes_the_whole_series_cast(...):               # series.cast ["axiom","wren"] → project.cast == both, character_id == "axiom"
```

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.** UI: in the Montage project panel, a "Герои в епизода" list with add/remove (from the character library), each showing its frozen view thumbnails.
- [ ] **Step 4: Run to verify they pass**, then the full suite.
- [ ] **Step 5: Commit** — `feat(montage): project cast frozen per member`

### Task 4: Beat cast, storyboard prompt, wardrobe, fallback

**Files:**
- Modify: `app/beats.py` (`Beat.cast`), `app/storyboard.py` (`SYSTEM`, `cast_block`, `merge_llm_beats`, `json_payload`), `app/llm.py` (`BeatLLM.cast`, `StoryboardLLM` bible wardrobe passes through), `app/montage.py` (replace `_hero_for_beat` use)
- Create: `app/beat_cast.py`
- Test: `tests/test_beat_cast.py`, `tests/test_storyboard.py`

**Interfaces:**
- Consumes: Task 1 (`VIEWS`, `identity_text`), Task 3 (`effective_cast`).
- Produces:
  - `Beat.cast: list[dict] = field(default_factory=list)`; each `{"id", "view", "outfit", "position"}`; `position` ∈ `left|center|right|foreground|background|""`.
  - `app/beat_cast.py`:
    - `default_view(shot_type: str, *, nearest: bool) -> str`: `close`/`extreme_close`/`reaction` → `closeup`; `over_shoulder` → `back` when `nearest` else `three_quarter`; `silhouette` → `side`; else `three_quarter`.
    - `normalize_beat_cast(beat, *, cast_ids: list[str], wardrobe: dict, outfits_by_id: dict[str, set[str]]) -> None`: drops ids not in `cast_ids` and adds flag `cast_unknown`; empty or unknown view → `default_view` (first entry is "nearest"); unknown outfit → wardrobe default for the beat's scene → `default`.
    - `legacy_cast(beat, hero_id: str, hero_names: set[str]) -> list[dict]`: the current `_hero_for_beat` matching (subject names, then words of the line) turned into one entry.
    - `beat_cast(project, beat, consistency) -> list[dict]`: `beat.cast` if set, else `legacy_cast` for a project whose `effective_cast` is the hero only.
  - `storyboard.cast_block(project, consistency) -> str`: one line per member: `- <id> (<name>): <identity>; outfits: <names>`; empty when no cast. Appended to the user message; `SYSTEM` gains the rule: "For each beat list the cast members visible on screen in `cast` with id, view (front|three_quarter|side|back|closeup), outfit and position. Never put someone in a beat they are not in. Put the outfit of each member per scene in `bible.wardrobe`."
  - `merge_llm_beats` copies `cast` from the patch, then `normalize_beat_cast` runs in `build_storyboard` after merge.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("shot,nearest,view", [("close", True, "closeup"), ("reaction", True, "closeup"),
    ("over_shoulder", True, "back"), ("over_shoulder", False, "three_quarter"),
    ("silhouette", True, "side"), ("wide", True, "three_quarter")])
def test_default_view(shot, nearest, view): ...

def test_unknown_cast_id_is_dropped_and_flagged():
    beat = Beat(id="s1b1", text="", cast=[{"id": "ghost", "view": "front", "outfit": "default"}])
    normalize_beat_cast(beat, cast_ids=["axiom"], wardrobe={}, outfits_by_id={"axiom": {"default"}})
    assert beat.cast == [] and "cast_unknown" in beat.flags

def test_unknown_view_and_outfit_fall_back():  # view "profile", outfit "tux" on shot "close", wardrobe s1→apron
    ... assert beat.cast[0]["view"] == "closeup" and beat.cast[0]["outfit"] == "apron"

def test_legacy_subject_maps_to_one_entry():   # hero "axiom", subject ["AXIOM"] → [{"id":"axiom","view":"three_quarter",...}]
def test_legacy_beat_without_hero_has_no_cast():

def test_storyboard_prompt_lists_the_cast(montage_runtime, cast_project, fake_llm):
    build_storyboard(...)  # fake_llm records messages
    assert "- wren (WREN):" in fake_llm.last_user_message

def test_storyboard_keeps_llm_beat_cast(...):   # fake LLM returns cast for s1b1 → saved on the beat
def test_old_beats_json_without_cast_loads():
```

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.** `MontageService` keeps `_hero_for_beat` only as a thin wrapper over `legacy_cast` until Task 7 removes its last caller.
- [ ] **Step 4: Run to verify they pass**, then the full suite (the existing storyboard tests must stay green: no cast means no change to the prompt).
- [ ] **Step 5: Commit** — `feat(storyboard): per-beat cast with views and wardrobe`

---

## Phase 3 — References and multi-reference ComfyUI

### Task 5: Choose references and number them in the prompt

**Files:**
- Create: `app/cast_refs.py`
- Modify: `app/schemas.py` (`ImageModel.max_input_images: int | None = None`), `app/image_service.py` (`prepare` takes `cast`)
- Test: `tests/test_cast_refs.py`, `tests/test_images.py`

**Interfaces:**
- Consumes: Task 1 (`view_entries`, `identity_text`, `outfit_text`), Task 3 (`resolve_character(id, project)`).
- Produces:
  - `pick_view_image(entity, view: str, outfit: str) -> int | None`: exact view+outfit → same outfit `three_quarter` → `front` → `any` → any view of that outfit → any image (lowest index) → `None` with no images.
  - `@dataclass CastRefs: images: list[str]` (data URLs) · `prompt: str` · `trimmed: bool` · `text_only: list[str]` (ids described by text only).
  - `build_cast_references(entries: list[dict], characters: dict[str, ConsistencyEntity], *, location_image: str | None, limit: int, style_text: str = "") -> CastRefs`. Order: characters in `entries` order, then location. Over the limit: drop location first, then the last characters (described by text). Prompt per character: `<Name> from image <n> (<identity>; wearing <outfit text>) <position phrase>.`; text-only: `<Name> (<identity>; wearing …) <position phrase>.`; location: `Background and light as in image <n>.`; then the beat prompt is appended by the caller.
  - `ImageModel.max_input_images`; `effective_limit(model) -> int` = value, or 4 when `None`, or 0 when `model.input_images is False`.
  - `ImageService.prepare(payload)`: when `payload["cast"]` is a non-empty list, resolves each id through `resolve_character(id, payload.get("project"))`, takes the location from `reference_asset_ids[0]` (gallery data URL), builds `CastRefs`, sets `input_images = refs.images`, `prompt = refs.prompt + " " + beat prompt + style block`, and returns `refs.trimmed` in the request's `extra`. Without `cast`, today's path is unchanged.

- [ ] **Step 1: Write the failing tests**

```python
def test_exact_view_and_outfit_wins(): ...            # views [front/default, side/apron, side/default] → ("side","apron") → 1
def test_falls_back_to_three_quarter_then_front():   # ("back","default"), only front+three_quarter → three_quarter index
def test_legacy_character_returns_first_image():     # no views → ("closeup","default") → 0
def test_no_images_returns_none():

def test_two_characters_and_location_within_limit_4():
    refs = build_cast_references([axiom_left, wren_right], chars, location_image=LOC, limit=4)
    assert len(refs.images) == 3 and not refs.trimmed
    assert refs.prompt.startswith("AXIOM from image 1") and "WREN from image 2" in refs.prompt
    assert "Background and light as in image 3" in refs.prompt

def test_location_is_dropped_first_at_limit_2():      # same input, limit 2 → 2 images, no "image 3", trimmed True
def test_third_character_is_text_only_at_limit_2():   # 3 entries, limit 2 → text_only == ["bolt"], "image 3" absent
def test_one_image_per_character_even_with_many_views():
def test_prepare_without_cast_is_unchanged(images_runtime):   # snapshot of today's request for a hero payload
def test_prepare_with_cast_numbers_images(images_runtime):   # comfyui klein → 2 input images, prompt starts "AXIOM from image 1"
```

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.** `ImageModel.from_dict` must accept the new optional key; YAML provider files may set it.
- [ ] **Step 4: Run to verify they pass**, then the full suite.
- [ ] **Step 5: Commit** — `feat(images): one reference per visible character, numbered in the prompt`

### Task 6: ComfyUI passes every reference

**Files:**
- Modify: `app/providers/comfyui_reference.py` (`reference_workflow`), `app/providers/comfyui.py` (`_generate_one`, klein `ImageModel` gets `max_input_images=2`)
- Test: `tests/test_comfyui_reference.py`, `tests/test_comfyui.py`

**Interfaces:**
- Produces:
  - `reference_workflow(spec, request, seed, reference_pngs: list[bytes]) -> dict` (the old single `reference_png` argument is replaced; update the one caller). For each PNG k: `LoadImage` → `ImageScaleToTotalPixels` (`megapixels` 0.5 when len ≥ 2, 1.0 for one) → `VAEEncode` → `ReferenceLatent` chained on the positive conditioning; a second chain of `ReferenceLatent` nodes on the negative conditioning uses the same latents. `KSampler.positive`/`negative` take the last node of each chain.
  - `LocalImageSpec.max_references: int = 1`; klein sets 2. `list_models` copies it into `ImageModel.max_input_images`.
  - `_generate_one` uploads `request.input_images[:spec.max_references]` with `upload_reference` and passes the list.

- [ ] **Step 1: Write the failing tests**

```python
def test_two_references_chain_on_positive_and_negative():
    graph = reference_workflow(KLEIN, req, seed=1, reference_pngs=[PNG, PNG2])
    loads = [n for n in graph.values() if n["class_type"] == "LoadImage"]
    scales = [n for n in graph.values() if n["class_type"] == "ImageScaleToTotalPixels"]
    refs = [k for k, n in graph.items() if n["class_type"] == "ReferenceLatent"]
    assert len(loads) == 2 and {s["inputs"]["megapixels"] for s in scales} == {0.5}
    assert len(refs) == 4
    sampler = next(n for n in graph.values() if n["class_type"] == "KSampler")
    assert sampler["inputs"]["positive"][0] in refs and sampler["inputs"]["negative"][0] in refs
    assert sampler["inputs"]["positive"][0] != sampler["inputs"]["negative"][0]

def test_one_reference_scales_to_one_megapixel():   # existing test updated to the list form, megapixels == 1.0
def test_generate_one_uploads_every_reference(fake_comfy_client):  # 2 input images → 2 uploads, 3 given → 2 uploads
def test_klein_declares_two_references():          # list_models → max_input_images == 2
```

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.** Keep the spike's node wiring (scratchpad `spike_two_refs.py` is the reference; it is throwaway, do not import it).
- [ ] **Step 4: Run to verify they pass**, then the full suite.
- [ ] **Step 5: Commit** — `feat(comfyui): chain several references through ReferenceLatent`

### Task 7: Montage stills use the beat cast

**Files:**
- Modify: `app/montage.py` (`_beat_image_payload`, `estimate_beat_frames` video payload, remove `_hero_for_beat`)
- Test: `tests/test_montage_cast_stills.py`, existing `tests/test_montage*.py`

**Interfaces:**
- Consumes: Task 4 (`beat_cast(project, beat, consistency)`), Task 5 (`prepare` with `cast`, `refs_trimmed` in request extra).
- Produces:
  - `_beat_image_payload(project, beat)`: with a non-empty `beat_cast` and a project `cast` (non-legacy), sends `cast` and no `character_id`; for a legacy hero project sends `character_id` exactly as today.
  - After generating, a beat whose request was trimmed gets flag `refs_trimmed`.
  - The i2v payload's `character_id` uses the first beat cast member or `None`.

- [ ] **Step 1: Write the failing tests**

```python
def test_legacy_hero_payload_is_unchanged(montage_runtime, hero_project):  # subject ["AXIOM"] → character_id "axiom", no "cast"
def test_cast_beat_sends_cast(montage_runtime, cast_project):              # beat.cast axiom+wren → payload["cast"] ids == both, no character_id
def test_beat_without_visible_cast_sends_no_character(...):
async def test_trimmed_refs_flag_the_beat(montage_runtime, cast_project_three, fake_image_provider):  # → "refs_trimmed" in beat.flags
```

- [ ] **Step 2: Run to verify they fail.** · **Step 3: Implement.** · **Step 4: Run them and the full suite.**
- [ ] **Step 5: Measure three references (local, free, about 3 min).** With ComfyUI running, generate one still with AXIOM, WREN and a location still through the CLI on a test project; time it and look at it with the owner. If memory holds and the characters stay apart, raise klein to 3 in `comfyui.py` in a follow-up commit and note the result in the spec's "Spike result" section; otherwise leave 2 and note it.
- [ ] **Step 6: Commit** — `feat(montage): stills carry every visible cast member`

---

## Phase 4 — Candidates and cloud fallback

### Task 8: Several candidates per still, owner picks

**Files:**
- Modify: `app/beats.py` (`Beat.candidates`), `app/montage.py` (`estimate_beat_frames`, `generate_beat_frames` take `candidates`), `app/server.py` (stills route passes it; `PUT …/beats/{id}/media` keeps candidates), `app/cli.py` (montage stills `--candidates`), `app/static/app.js` (`renderBeats`)
- Test: `tests/test_montage_candidates.py`

**Interfaces:**
- Produces:
  - `Beat.candidates: list[str] = field(default_factory=list)`.
  - `candidates_for(beat, requested: int | None) -> int`: `requested` clamped to 1–3, else 2 when `beat.cast` else 1.
  - Generation calls `images.generate` once per candidate with `seed = base_seed + k` (the ComfyUI model has `max_n=1`); `beat.candidates` = all new asset ids, `beat.asset_id` = the first. A failed candidate is skipped; the beat fails only when all fail.
  - The estimate multiplies each still component by its candidate count and lists `candidates` per beat.
  - Choosing: the existing `PUT /api/projects/{name}/beats/{beat_id}/media` with an id from `candidates` sets `asset_id` and leaves `candidates` intact. Beats with `reuse_of` pointing here follow via `apply_reuse_assets` (unchanged).
  - UI: the beat card shows candidate thumbnails in a row; clicking one calls the PUT; the chosen one has a border. Label "Избери кадър".

- [ ] **Step 1: Write the failing tests**

```python
def test_default_candidates(): assert candidates_for(Beat(id="a", text="", cast=[{...}]), None) == 2
def test_candidates_are_clamped(): assert candidates_for(beat, 9) == 3 and candidates_for(beat, 0) == 1
async def test_estimate_counts_every_candidate(...):   # paid fake model $0.04, 2 cast beats → 0.16
async def test_generate_keeps_candidates_and_picks_first(...):
async def test_one_failed_candidate_keeps_the_other(...):
def test_picking_a_candidate_keeps_the_list(client, project_with_candidates):
```

- [ ] **Step 2–4:** fail → implement → pass + full suite; check the beat card in the UI.
- [ ] **Step 5: Commit** — `feat(montage): candidate stills per beat`

### Task 9: Per-beat cloud still

**Files:**
- Modify: `app/montage.py` (`estimate_beat_still`, `generate_beat_still`), `app/server.py`, `app/static/app.js`
- Test: `tests/test_montage_cloud_still.py`

**Interfaces:**
- Produces:
  - `POST /api/projects/{name}/beats/{beat_id}/still` body `{provider, model, candidates?, confirm}`: without `confirm` returns `{"estimate", "confirm_required": true}`; with it generates through the same `_beat_image_payload` with provider/model replaced, appends the new ids to `beat.candidates` and selects the first. The provider/model come from the request; the UI defaults to the last cloud model used, stored in `project.extra["cloud_image"]`. (Designer's call: the spec says "the project's cloud image model" and no such field exists.)
  - UI button on the beat card: "Направи в облака" → shows the estimate → "Потвърди".

- [ ] **Step 1: Write the failing tests** — no confirm → no provider call and an estimate; confirm → one call with the cast references and the beat's candidates extended; a local model id is refused with `Избери облачен модел.`
- [ ] **Step 2–4:** fail → implement → pass + full suite.
- [ ] **Step 5: Commit** — `feat(montage): per-beat cloud still with estimate and confirm`

---

## Phase 5 — View generation and camera continuity

### Task 10: Generate views and outfits from a base image

**Files:**
- Create: `app/characters/views.py`
- Modify: `app/server.py` (`POST /api/characters/{id}/views/generate`), `app/cli.py` (`character make-views`), `app/static/app.js`
- Test: `tests/test_character_view_generation.py`

**Interfaces:**
- Consumes: Task 1 (`identity_text`, `outfit_text`, `VIEWS`), Task 6 (single-reference ComfyUI).
- Produces:
  - `view_prompts(identity: str, outfit_text: str) -> dict[str, str]` for `front`, `three_quarter`, `side`, `back` (full body) and `closeup` (head and shoulders), each ending in "plain light grey background, even studio light, no props, no text".
  - `async generate_views(images: ImageService, character_id, *, base_index: int, outfit: str = "default", views: list[str] | None = None, seeds: int = 2) -> dict[str, list[str]]` → gallery asset ids per view, through the local ComfyUI model only (free); a non-local model is refused.
  - Picking: the existing `POST /api/characters/{id}/references` with `view` and `outfit` (Task 2).
  - UI: on a character, "Направи изгледи" from the selected image (and outfit), then the candidates grouped by view with "Вземи".

- [ ] **Step 1: Write the failing tests** — prompts contain the identity and outfit text and the background phrase for each of the five views; `generate_views` with a fake provider makes 5 × 2 calls, each with exactly the base image as reference; an unknown view or a cloud model raises `ValidationFailed`.
- [ ] **Step 2–4:** fail → implement → pass + full suite; generate AXIOM views once locally and show the owner.
- [ ] **Step 5: Commit** — `feat(characters): generate tagged views from a base image`

### Task 11: Camera continuity

Gate: start only after Task 7 Step 5. With a limit of 2, the camera still takes the location's slot (the location is dropped first anyway); with 3 it is added after the characters.

**Files:**
- Modify: `app/beats.py` (`Beat.camera: int | None = None`), `app/storyboard.py` (`SYSTEM` asks for `camera` per beat within a scene), `app/cast_refs.py` (`camera_image` argument), `app/montage.py` (generate camera-first beats first, pass the camera still)
- Test: `tests/test_camera_continuity.py`

**Interfaces:**
- Produces:
  - `camera_anchor(beats: list[Beat], beat: Beat) -> Beat | None`: the first beat of the same scene and same `camera`, if it is not `beat` itself.
  - `build_cast_references(..., camera_image: str | None = None)`: placed after characters, labelled `Same camera as image <n>: keep the background, layout and light.`; dropped before the characters but after the location.
  - Still generation orders each scene's camera-first beats before the rest so the anchor exists; an anchor with no chosen asset is skipped.

- [ ] **Step 1: Write the failing tests** — anchor found for the second beat of camera 1, none for the first, none across scenes; at limit 2 with two characters the camera still is dropped and `trimmed` is set; at limit 3 it is image 3 with the label; generation order puts anchors first.
- [ ] **Step 2–4:** fail → implement → pass + full suite.
- [ ] **Step 5: Commit** — `feat(montage): reuse a camera's first still for later beats`

---

## Self-review notes

- Spec coverage: goals 1 (T1), 2 (T3), 3 (T4), 4 (T5, T7), 5 (T6), 6 (T8), 7 (T2), 8 (T10), 9 (T11); per-beat cloud fallback (T9); wardrobe (T4); `max_input_images` (T5, T6); three-reference measurement (T7 Step 5); anti-goals: background leak (plain-background views T10, location labelled "background and light" T5), legacy behaviour (Review Focus 1), paid calls (T8 estimate, T9 confirm), one image per character (T5 test).
- Non-goals kept out: transition video, auto vision pick (left optional, no task), lip sync.
- Designer's calls added here: cloud model for T9 comes from the request and is remembered in `project.extra["cloud_image"]`; candidates are separate `generate` calls with consecutive seeds; `character_id` stays the hero alongside `cast`.
