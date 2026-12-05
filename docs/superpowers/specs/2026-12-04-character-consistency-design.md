# Character consistency across a series: design

Date: 2026-12-04. Status: draft for the owner's approval.

## Intent

Every character of a series looks the same in every still and every episode: face, body, proportions. This also
holds when two or three characters share a shot. No episode has been produced yet, so this is built in before
production instead of being fixed afterwards. Other series and other characters will follow, so the model is
general: nothing is specific to "Before the Shutdown".

The ideas come from HKUDS/ViMax (MIT): per-character views from several angles, a split between features that never
change and the clothing of a scene, a per-shot choice of one view per visible character, shots grouped by camera,
and several candidates per still. Atelier re-implements them in its own code; no ViMax code is copied.

## What exists today

- `ConsistencyEntity` (characters and styles, `data/characters/<id>/meta.yaml`) has one free text `description`,
  a `profile` (look, outfit, distinct_marks, style_id, singer) and an untagged list `image_paths`.
- `characters/generator.py` makes up to three head-and-shoulders portraits (front, three-quarter, profile).
- A Montage project has one hero: `MontageProject.character_id`, frozen into `projects/<name>/hero/`.
  The series writers room has a `cast` list, but `writers/export.py` passes only its first member to the episode.
- A beat has `subject: list[str]`; `_hero_for_beat` decides whether the one hero is visible.
- `ImageService.prepare` sends all of the hero's images, then style images, then the location still from the bible.
- **The local ComfyUI provider uses only the first reference** (`providers/comfyui.py:290`), so locally the
  model sees one portrait of the hero and never sees the location still or any other character.

## Spike result (2026-12-04)

Local ComfyUI, FLUX.2 klein 4B, RTX 2050 4 GB. Two references (AXIOM front view and WREN front view, each scaled to
0.5 MP) chained through `ReferenceLatent` on both the positive and negative conditioning, prompt naming "the robot
from image 1" and "the android woman from image 2". Three seeds: in all three both characters were recognisable and
not blended. Without references AXIOM was a different robot. About 50 s per 1280x720 still; memory was not a problem.
Weak points: AXIOM's head drawn a little large in places; seated poses behind a table sometimes confuse the legs.
Script: scratchpad `spike_two_refs.py` (throwaway).

Three references (2026-12-05, after the feature landed): AXIOM, WREN and a location still, 0.5 MP each, on the same
laptop: 51–59 s per still, about 3 GB VRAM left free, both characters recognisable and apart, background kept. klein's
limit was raised to 3. Use a location still without people: given an earlier shot as the location, the model also
copied that shot's action.

## Goals

1. A character has a fixed **identity** (face and body, never changes) and named **outfits** (clothing, carried
   items, damage). Reference images are tagged with a **view** and an **outfit**.
2. A project has a **cast** of several characters, each frozen for the project like the hero is today.
3. Each beat lists the **visible characters**, each with a view and an outfit.
4. Each still gets one reference per visible character (the image whose view and outfit match best), plus the
   location still. The prompt says which image is whom.
5. The local ComfyUI provider passes all references, not only the first.
6. Each beat still can have 2–3 candidates; the owner picks one in the UI.
7. Existing reference sheets (AXIOM, WREN) can be imported with their views and outfits.
8. New views are made locally from one chosen base image, as `axiom_ref.py` does, full body, not only head and
   shoulders.
9. Later (phase 5): beats of the same camera in a scene reuse the camera's first still as a reference, so the
   background does not jump.

## Non-goals

- ViMax's transition video for a new camera angle (a paid video per camera; too costly for the gain).
- Automatic vision choice of the best candidate as the default (possible later as an option).
- Making the video model keep the characters (LTX gets the chosen still as its first frame; that is its job).
- Lip sync.

## Anti-goals (a failure even if it works)

- Backgrounds of reference images leaking into scenes. Views are on plain backgrounds; scene stills used as
  references (phase 5) are labelled as "background only".
- Existing single-hero projects and stills changing behaviour or breaking.
- Any paid call without the usual estimate → confirm.
- A character's face drifting because two references of the same character disagree (only one image per character
  per still).

## Constraints

- RTX 2050, 4 GB: local generation is the default and free. Two references are proven; three are untested and must
  be measured before the limit is raised.
- Tests never touch the network. UI copy is Bulgarian. Prompts for image models are English.
- Old data must load: an untagged image is view `any`, outfit `default`.

## Approaches

| | How | Trade-off |
|---|---|---|
| **A (chosen)** | All references in one pass: one view per visible character + location, chained `ReferenceLatent` locally, or a multi-reference cloud model | One pass, fast, free locally. Risk was blending characters on 4 GB; the spike showed it works for two |
| B | Draw the scene with one character, then add each further character in its own region with its own single reference | Works with one reference, but slower, needs masks, each step can spoil the previous |
| C | Solo shots local; shots with two or more characters always on a paid cloud model | Safe quality, but every shared shot costs money |

The owner chose **A**. C stays as a per-beat fallback: "make this still in the cloud" with estimate → confirm,
for the few shots klein gets wrong.

## Design

### 1. Character model (identity, outfits, views)

`profile` gains (all optional, old characters keep working):

```yaml
identity: "tall household robot, light grey matte plastic, orange shoulder pads and joints, ribbed waist,
           ONE large black lens with an amber iris as its only eye, no antenna"   # English, never changes
outfits:
  default: ""                          # nothing extra
  apron: "a small checked kitchen apron"
views:                                 # one entry per image_paths index
  - {index: 0, view: front, outfit: default}
  - {index: 1, view: three_quarter, outfit: default}
```

Views: `front`, `three_quarter`, `side`, `back`, `closeup`, `any`. An image with no entry is `any` / `default`.
`identity` falls back to `description` when empty. The character's `seed` and `style_id` stay as they are.

### 2. Making and importing views

- **Import**: CLI `python -m app character import <id> <files…> --view front --outfit default` and the same in the
  character's page (pick view and outfit per image). A helper maps file names like `01_front_a.png`,
  `02_three_quarter`, `03_side`, `04_back`, `05_head` to views, so a whole reference folder imports at once.
- **Generate views**: from one chosen base image, local ComfyUI makes full-body `front`, `three_quarter`, `side`,
  `back` and a `closeup` on a plain light grey background, 2 seeds each, as gallery candidates. The owner picks;
  picked images become tagged views. Same for a new outfit: base image + outfit text → the same view set.

### 3. Project cast

- `MontageProject.cast: list[str]` (character ids). `character_id` remains and is treated as a cast of one when
  `cast` is empty. Each cast member is frozen into `projects/<name>/cast/<id>/` (the existing `hero/` folder is read
  as the frozen copy of `character_id`).
- `writers/export.py` passes the whole series cast, not only the first member.
- The UI lists the cast with each member's views; locking works per member.

### 4. Who is in each beat

- `Beat` gains `cast: list[{id, view, outfit, position}]` (`position`: `left|center|right|foreground|background`,
  optional). `subject` stays for names that are not cast members.
- The storyboard prompt receives the cast (id, name, one-line identity, outfits) and fills `cast` per beat.
  A scene-level wardrobe in the bible (`wardrobe: {scene_id: {character_id: outfit}}`) sets the default outfit.
- Deterministic fallback when the LLM leaves `view` empty: `close`/`extreme_close`/`reaction` → `closeup`,
  `over_shoulder` → `back` for the character nearest the camera and `three_quarter` for the other,
  `silhouette` → `side`, otherwise `three_quarter`. Unknown outfit → the wardrobe default → `default`.
- `_hero_for_beat` is replaced by the cast list; old projects map `subject` containing the hero to one cast entry.

### 5. Choosing references and writing the prompt

For each still, in order:

1. One image per visible cast member: exact view and outfit; else same outfit with `three_quarter`, `front`, `any`;
   else any view of the outfit; else any image. Never two images of one character.
2. The location still from the bible, if any (labelled "background and light only").
3. Phase 5: the first still of the same camera.

If the list is longer than the model's limit, the characters keep their places and the location still is dropped
first; with more characters than the limit, the extra ones are described by text only and the beat is flagged
`refs_trimmed`. Limit: a new optional `max_input_images` on the image model entry (no such field exists yet;
absent means "no limit known", treated as 4). ComfyUI klein declares 2 until three are measured; cloud models get
the value their provider documents.

The prompt names each reference by position, e.g.
`The robot AXIOM from image 1 (identity text, outfit text) stands on the left. WREN from image 2 (…) sits on the
right. Background and light as in image 3.` followed by the beat prompt and the style. This replaces the single
`[Character: …]` block when a cast is present; with no cast `compose_prompt` stays as it is.

### 6. Local ComfyUI with several references

`reference_workflow` takes a list of PNGs: each one is uploaded, scaled (`ImageScaleToTotalPixels`, 0.5 MP each when
there are two or more, 1.0 MP for one), encoded and chained through `ReferenceLatent` on both positive and negative
conditioning, as in the spike. The klein model entry declares `max_input_images`.

### 7. Candidates and choice

- Montage's "make stills" takes `candidates` (1–3, default 2 for beats with cast, 1 otherwise). The estimate counts
  every candidate (free locally, real money in the cloud).
- `Beat` gains `candidates: list[asset_id]`; `asset_id` is the chosen one (first by default). The beat card shows the
  candidates; clicking one makes it the still. Reuse (`reuse_of`) follows the chosen one.
- Per-beat "make in the cloud" uses the project's cloud image model with the same references, estimate → confirm.
- Optional later: vision auto-pick using the project's vision model, as a paid call with confirm.

### 8. Camera continuity (phase 5)

The storyboard adds `camera` (a small number) per beat within a scene; beats with the same camera share the angle.
The first beat of a camera is made as above; later beats of that camera add its still as a reference labelled
"same camera: keep the background, layout and light". Kept out of the first phases because it adds a reference and
the 2-reference limit is tight; it needs the three-reference measurement first.

## Phases

1. Character model (identity, outfits, tagged views) + import CLI/UI + import of AXIOM and WREN.
2. Project cast + per-beat `cast` + storyboard and writers export changes.
3. Reference choice + prompt with numbered images + multi-reference local ComfyUI (+ measure 3 references).
4. Candidates and choice in the UI + per-beat cloud fallback.
5. Generating views/outfits from a base image; camera continuity.

Each phase ships on its own and leaves old projects working.

## Calls made by the designer (the owner may override)

- Views are a fixed list of six; outfits are free names per character.
- One image per character per still, location still dropped first when over the limit.
- Two candidates by default for beats with cast.
- Camera continuity and view generation come last.
- `identity` is English text because it goes into the image prompt; names and notes stay in Bulgarian.

## Left to the builder

Exact UI layout of the cast and candidate pickers, YAML field names beyond those above, file-name patterns of the
import helper, and test fixtures.
