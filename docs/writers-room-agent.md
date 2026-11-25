# Writers room: guide for an AI agent

The writers room writes a whole series from one idea and hands each script to Montage. Everything below runs from the repository folder with the project's Python (`.venv\Scripts\python.exe` on Windows, `.venv/bin/python` elsewhere). Add `--json` to read results as data.

## 1. Pick a format

```
python -m app series formats
```

Each format has a default mode (`serial` or `episodic`) and a usual episode length. Choose the one that matches the request. User formats live in `data/writing_formats/*.yaml`; a file with the same `id` replaces the built-in one in `config/writing_formats/`.

- **serial**: one story across the season (three-act arc, cliffhangers, characters change).
- **episodic**: standalone episodes with the same cast; characters never change.

## 2. Create the series

```
python -m app series new --title "Fox Tales" --idea "a fox mechanic and her mole friend fix the town's machines" \
  --format sitcom-shorts --episodes 8 --minutes 2 --cast pip --style pixar-3d --aspect 9:16 --json
```

- `--cast` takes character ids from the catalog (`GET /api/characters`). Their names and looks are kept.
- `--tier basic|good|frontier|local` picks the writer tier; without it the Settings default tier is used. `python -m app series tiers --refresh` shows which model each tier uses, its price and whether it still exists on OpenRouter.
- `--model <id>` uses exactly that model instead of a tier; `ollama:<name>` writes locally (nothing leaves the machine).
- `--language` defaults to English (the Kokoro voice speaks English).

## 2b. Style references (when the person names videos, a channel or a folder)

When the request is "make it like these videos / this channel / the videos in folder X":

```
python -m app series refs <slug> --add "https://www.youtube.com/@channel" --notes "what they like about it"
python -m app series refs <slug> --add "C:\path\to\liked-video.mp4"
python -m app series refs <slug> --analyze --json
```

- Video files can also be dropped straight into the folder that `series refs <slug>` prints.
- `--analyze` turns each new reference into text (captions via `yt-dlp`, speech via `faster-whisper`), measures words per minute and shot length, saves 6 still frames per video (`references/<id>/frames/`, for agents that can see images), and condenses everything into style notes (`references/style.json`).
- Every later prompt follows those style notes. Only the craft is imitated (hook, structure, pace, voice); never copy text, names or plots from the references.
- If the output says `missing yt_dlp` or `faster_whisper`, ask the person before installing them (`.venv\Scripts\pip install yt-dlp faster-whisper`).
- A run of `--stage all` analyses references first if the style notes are missing.

## 3. Write up to the pilot, then stop

```
python -m app series generate <slug> --stage bible
python -m app series generate <slug> --stage outline
python -m app series generate <slug> --stage pilot
python -m app series show <slug> --json
```

Progress lines go to stderr. Every step is saved, so a failed run can be repeated and finished parts are kept.

**Stop here and show the pilot to the person.** The pilot is a 60-second spot that tests the style. Export it if they want to see it made:

```
python -m app series export <slug> --pilot
```

That creates the Montage project `<slug>-pilot`. Making images or video there costs money and always asks for confirmation. Do not confirm costs on the person's behalf.

## 4. Record the verdict

```
python -m app series pilot-review <slug> --approve
python -m app series pilot-review <slug> --reject --notes "brighter, fewer jokes about food"
```

Rejection notes become mandatory producer notes in every later prompt. After a rejection, run `generate --stage pilot` again.

## 5. Write the episodes

```
python -m app series generate <slug> --stage episodes
python -m app series generate <slug> --stage episodes --episode 3 --regenerate
```

Episodes are written scene by scene. Finished episodes are skipped. An episode the person edited by hand is only rewritten when it is named with `--episode N --regenerate`.

If a run stops (an error, or the process was closed), continue it with the same request; finished parts are skipped:

```
python -m app series generate <slug> --resume
```

A series that is being written by another process (the server or another CLI) is refused with `error: ... друг процес`. Wait and try again; do not delete it.

If the model keeps returning invalid answers, change it, or drop producer notes that no longer apply:

```
python -m app series set <slug> --tier frontier
python -m app series set <slug> --model ollama:gemma4:12b
python -m app series set <slug> --language Bulgarian --aspect 9:16 --clear-notes
```

## 6. Hand episodes to Montage

```
python -m app series export <slug> --episode 1
```

This creates the project `<slug>-e01`, with the scenes already split, the series style and the main hero locked. From there the usual Montage commands apply (`storyboard`, `hook`, `narrate`, `render`). An existing project is only replaced with `--overwrite`.
