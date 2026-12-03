# Singers and singing-shot modes (roadmap step B1)

Date: 2026-12-03. Covers Atelier (main work) and MeloForge Studio (the "Клип в Atelier" form).

## Why

The owner wants music videos where a song is sung by one recognisable performer, chosen from a
library of male and female singers. Today:

- Atelier makes singing close-ups (lip-sync on the vocal stem) only when a lip-sync model is chosen.
- The face changes from shot to shot, because the script writer picks "a cast member who fits the line".
- MeloForge never sends a lip-sync model, so clips made from MeloForge never have singing shots.

## Goals

1. **Singer library.**
   - A singer is an ordinary Atelier character marked as a singer, with a voice: `male` or `female`.
   - It is created and edited in the existing "Герои" screen, with the same reference portraits.
2. **Constant performer.**
   - When a clip has a singer chosen, every singing shot shows that singer.
   - Each singing shot is still a new picture (pose, light and background follow the scene), drawn from the
     singer's description and reference portraits.
3. **Three singing modes** for a music video:
   - `mixed` (default): today's behaviour. Up to `lipsync_max` sung lines (choruses first) become singing
     close-ups; everything else is story.
   - `singing`: every sung line of at least 1.2 s becomes a singing close-up; the instrumental parts stay story.
     The number is limited only by the budget.
   - `story`: no singing shots, whatever lip-sync model is set.
4. **MeloForge** "Клип в Atelier" form gains three controls, each loaded from Atelier:
   - the mode;
   - the singer;
   - the lip-sync model, with its price for 5 s.

## Non-goals

- Duets (two singers alternating lines). Later, on top of this.
- Detecting instrumental pauses from the energy of the vocal stem (in the roadmap).
  - Line times already come from speech recognition on the vocal stem, or from the package.
  - Singing goes on the sung lines; the gaps between them are the instrumental parts.
- New lip-sync models. The Modal server (roadmap step C) plugs in later through the same catalog.
- Lyrics clips (`mode: lyrics`) are unchanged; they never sing.

## Anti-goals

- A singer's face that drifts between shots when the image model can take reference photos.
- Paid work without the existing estimate-and-confirm step.
- With no singer chosen, any change to today's clips.

## Approaches considered

- **A (chosen by the owner): singers are characters with a singer flag.**
  - Reuses the library, its portraits, AI-assisted creation and reference handling in `image_service`.
  - Image models that take reference photos (local FLUX.2 klein) keep the face. Others get the text
    description only; the UI says the face may differ.
- B: a separate singer library with one fixed portrait reused as the start picture of every singing shot.
  - The most stable face and the cheapest.
  - Rejected because every singing shot becomes the same frame, which is monotonous in `singing` mode,
    and it is a second library to maintain.

## Design

### Atelier: data

- A character's `profile` gains two keys:
  - `singer: true`;
  - `voice: "male" | "female"`.
- Nothing else in the character store changes.
- New endpoint `GET /api/singers` → `{"singers": [{id, name, voice, description, portrait_url, has_refs}]}`.
  It lists only characters with `singer: true`. `portrait_url` is the first reference image (or null).

### Atelier: clip options (`MusicVideoService._options`)

- `sing_mode`: `"mixed" | "singing" | "story"`, default `"mixed"`. Any other value: 400.
- `singer_id`: a character id or empty.
  - The id must exist and be a singer, otherwise 400 with a Bulgarian message.
  - With `local_only` or no lip-sync model it is kept: the singer is also drawn in the story shots'
    cast (see below) but nothing sings.
- `lipsync_max` stays as is and only applies to `mixed`.

### Atelier: planning (`create`)

- `story`: `lipsync_model` is cleared and a note is added to the warnings.
- `mixed`: `mark_singing(shots, analysis, lipsync_max)` as today.
- `singing`: `mark_singing(shots, analysis, max_count=<all lines>)`. The merge rule and the 8 s cap per shot stay.
- The estimate already prices every singing shot (`_estimate`, `lip-sync` row).
  - If the money runs out during the run, the existing per-shot check in `_lipsync` applies: the remaining
    sing shots keep their still close-up, marked "бюджетът свърши".
  - The warnings add one line naming how many sung lines got a singing shot.

### Atelier: script and pictures

- The script writer (`script.py`) gets the singer when one is set.
  - The singer joins the cast with their description.
  - Sing slots must show that person, not "a cast member who fits the line".
- `full_prompt` for a sing shot names the singer's description instead of "the singer is one of …".
- The still request for a sing shot adds `character_id: singer_id`.
  - `image_service.prepare` then appends the description and the reference portraits.
  - The `identical faces, same outfit, clones` negative is dropped for sing shots only.
- Story shots do not get `character_id`; the singer may appear in them only as the script writes it.

### Atelier: UI

- **"Герои" form:**
  - a "Певец/певица" checkbox;
  - a voice select (мъжки / женски) shown when the box is ticked.
  - The list shows a 🎤 badge on singers.
- **Music video form** (`index.html` / `clip.js`):
  - a "Пеещи кадри" select (Смесено / Само пеене / Само история);
  - a "Певец" select (`Без постоянен певец` + singers).
  - The existing "Пеещи кадри (най-много)" field shows only for `mixed`.
  - Under the singer select there is a hint when the chosen image model ignores references.
- **CLI:** `musicvideo create --sing-mode … --singer …`.

### MeloForge

- `AtelierVideoRequest` gains:
  - `sing_mode: Literal["mixed","singing","story"] = "mixed"`;
  - `singer_id: str | None` (pattern `^[a-z0-9-]{1,80}$`);
  - `lipsync_model: str | None` (max 80).
  - All three are passed through to Atelier.
- New proxies, both returning 503 with "Atelier не работи." when it is down, like the video-model list:
  - `GET /api/v1/atelier/singers` → Atelier `/api/singers`;
  - `GET /api/v1/atelier/lipsync-models` → Atelier `/api/lipsync/models`.
- **`VideoPage.tsx`**, kind `atelier`, hidden when `localOnly`:
  - mode select;
  - singer select;
  - lip-sync model select listing available models as "име · $0.xx за 5 s". The first option is
    "Без пеене", which also sets mode `story`.
- Changing any of them clears a stale estimate, like the other settings.
- The desktop app is rebuilt and reinstalled after merge (owner's go-ahead).

## Tests (no network)

Atelier:
- `_options` validation:
  - a bad `sing_mode`;
  - an unknown singer;
  - a non-singer character.
- `/api/singers` lists only flagged characters.
- Planning:
  - `story` gives zero sing shots even with a model;
  - `singing` gives a sing shot for every line ≥ 1.2 s, fake analysis with 10 lines;
  - `mixed` respects `lipsync_max`.
- A sing shot's image payload carries `character_id` and lacks the clones negative; a story shot's does not.
- The script prompt contains the singer's description when set.

MeloForge:
- The request passes the three new fields through to the Atelier client (fake client).
- The two proxies return Atelier's lists and 503 when it is down.
- The frontend builds; checked in the browser on the dev server.

## Left to the builder

- Exact wording of hints and of the script-writer instruction.
- Whether the singer select also offers "create a singer" (a link to "Герои" is enough).
- Paid checks need the owner's go-ahead:
  - one real lip-sync shot (~$0.10 on fal);
  - a real singing clip.
