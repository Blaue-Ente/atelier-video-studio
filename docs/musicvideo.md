# Music video mode (Клип)

A song comes in, a clip comes out. The song is the clock: every cut lands on a bar line, the song is the only
sound, and the picture never drifts from it.

## Pipeline

1. **Song package**: a folder MeloForge exports (`song.json`, schema `meloforge.song/1`). MeloForge's older
   song folders (`song.json` with `payload`/`metadata`, `master.*`, `lyrics.txt`) also work.
2. **Listening** (`app/musicvideo/analysis.py`, numpy only):
   - the beat grid comes from the package BPM, or is estimated, with its phase fitted to the onsets;
   - bar lines sit on the strongest low-band hits;
   - energy is measured per bar;
   - sections come from the `[Verse]`/`[Chorus]` tags;
   - lyric line times come from three sources, best first:
     1. `lyric_timing` in the package;
     2. Whisper on `vocals.wav`, aligned to the known lyrics, so recognition errors never reach the text;
     3. an estimate inside the sections.

   Whisper on the full mix is off by default: on a sung mix it misplaced lines by 20 s or more.
3. **Shot slots** (`shots.py`):
   - cut length per section kind is rounded to whole bars: choruses about 2.8 s, verses 4.5 s, intro and outro 6–7 s;
   - modes:
     - `stills` (A): every shot is a still;
     - `mixed` (B, default): choruses, the loudest other section and the opening shot are video, the rest stills;
     - `video` (C): every shot is video;
   - a budget turns the least important video shots back into stills until the estimate fits.
4. **Writer** (`script.py`):
   - it gets the song as data (sections, timed lines, energy, slots) plus the producer notes;
   - it returns a concept, a look, a cast of 1–3 people and a prompt for every slot;
   - slots it skips, or a failed call, get a fallback prompt, so a clip is always made.
5. **Generation**:
   - stills come first (ComfyUI locally, or Flux-3 Klein on OpenRouter);
   - each video shot is image-to-video from its still (fal MiniMax H3 Max Turbo, $0.015/s);
   - a refused still reuses its neighbour;
   - the budget is checked before every paid call.
6. **Render** (`render.py`):
   - frame counts per shot come from cumulative times, so there is no drift;
   - stills get Ken Burns moves, stronger in choruses; video clips are cropped and trimmed to their bar span;
   - the song is muxed as the only audio;
   - lyrics on screen (ASS subtitles) are optional;
   - a sync report gives the cut offsets, total drift and how many lines were heard.

Nothing paid starts before confirmation. The writer runs after confirmation, too.

## Lyrics clip (`mode: "lyrics"`)

A lyric video: few pictures, many cuts, the words of the song appearing as they are sung. It needs Vork
(`Tools/vork/vork.exe`, `%LOCALAPPDATA%\Programs\vork` or `VORK_BIN`); without it `create` refuses.

- **Cuts and pictures.** A cut every 1–2 bars (about 2.5 s). Only 8–12 pictures are made, one per "look"; each
  is reused. All choruses share theirs and replay them in the same order, as do all verses; intro, bridge and
  outro have their own. The writer picks one silhouette subject per look and one two-colour palette for the clip.
  Pictures cost only once each (free with `local_only`: ComfyUI FLUX.2 klein).
- **Pictures.** Flat duotone silhouettes, the subject small at one edge, one seamless open side for the words.
  After a picture is made Atelier measures which side is really empty and whether it is light or dark; the
  words go there, dark on light and light on dark.
- **Words.** Line times come from the package (`lyric_timing`); when a line carries `words` (MeloForge forced
  alignment), each word fades in at its sung time, else the line's words are spread by length. A line shows
  0.25 s early and is split at every cut, so each part sits in its own picture's empty side. Punctuation is
  not drawn (Vork would show it before its word).
- **Render.** The whole clip is one Vork 2D scene (`<project>/vork/scene.json`): slow push or pull and a small
  drift per shot. FFmpeg then adds the song, light grain, a grade and a vignette (≤ 6 Mbit/s).
- Lip-sync, AI video and parallax are off in this mode; `lyrics_on_screen` is on unless set to `false`.

## API (http://127.0.0.1:8765)

Call it from a backend. Atelier sends no CORS headers.

| Call | Body / result |
|---|---|
| `POST /api/musicvideo` | `{song_dir, mode, aspect: 16x9\|9x16, lyrics_on_screen, local_only, budget_usd, notes, hd?, writer_model?, image_model?, video_model?, name?}` → `{project, status: "needs_confirm", estimate, shots, sections, warnings}` |
| `POST /api/musicvideo/{project}/confirm` | starts in the background → `{status: "running", job_id}` |
| `GET /api/musicvideo/{project}` | `status`, `stage`, `pct`, `spent_usd`, `outputs.video`, `sync_report`, `error`, `script`, `shots` |
| `GET /api/musicvideo/{project}/video` | the MP4 |
| `GET /api/musicvideo` | all clips |

`status` is one of `needs_confirm`, `running`, `done`, `failed` or `interrupted`. Confirm again to resume: finished
stills and clips are kept.

## CLI

```
python -m app musicvideo create --song-dir <folder> [--mode stills|mixed|video|lyrics] [--local] [--budget 1.05] [--lyrics] [--aspect 9x16] [--notes "..."] [--confirm]
python -m app musicvideo confirm <project>
python -m app musicvideo status <project>
python -m app musicvideo list
```

## Song package (`song.json`)

```json
{
  "schema": "meloforge.song/1",
  "song_id": "...", "title": "...", "artist": "...", "genre": "...", "prompt": "ACE-Step style text",
  "language": "bg", "bpm": 104, "timesignature": "4", "keyscale": "A minor", "duration": 100.0,
  "lyrics": "[Intro]\n\n[Verse 1]\n...",
  "lyric_timing": [{"start": 12.3, "end": 15.1, "text": "line"}],
  "files": {"master": "master.wav", "mp3": "master.mp3", "vocals": "vocals.wav", "instrumental": "instrumental.wav"},
  "voice": {"name": "..."}
}
```

- File paths are relative to the folder, and files outside it are refused.
- `vocals.wav` must be sample-aligned with the master: same start, same length.
