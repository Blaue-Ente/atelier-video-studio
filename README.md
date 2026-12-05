# Atelier

A small, private, **local-only** web app for AI **video**, **still-image**, and **montage** (long-form YouTube cuts). It is meant for two users on Nikolay’s machines: Nikolay in a browser, and an assistant bot on the Linux box via the CLI.

Nothing is deployed to the cloud. The server binds to `127.0.0.1` by default. There are no accounts. API keys never leave this computer except as an `Authorization` header to the provider they belong to.

Default video providers: **OpenRouter Video API** and **fal.ai** (queue API for image-to-video / text-to-video)
<https://openrouter.ai/docs/guides/overview/multimodal/video-generation>
<https://fal.ai/docs/documentation/model-apis/inference/queue>

Default image provider: **OpenRouter Image API** (chat completions with `modalities: ["image","text"]` as fallback)
<https://openrouter.ai/docs/guides/overview/multimodal/image-generation>

## Requirements

- **Python 3.10–3.12** (3.12 preferred). **Not 3.13** — Kokoro does not install there. `start.sh` / `start.bat` look for 3.12.
- Windows, macOS, or Linux (including an Ubuntu server with CPU only — no GPU needed; generation runs at the provider)
- **ffmpeg** on PATH for Montage / Render (the app starts without it; Preview and Final stay disabled until it is installed)

## Install and start

From this folder:

### Windows

```bat
start.bat
```

or PowerShell:

```powershell
.\start.ps1
```

The script creates `.venv`, installs dependencies on first run, writes `.env` from `.env.example` if needed, and opens the browser at `http://127.0.0.1:8765/`.

### macOS / Linux

```bash
chmod +x start.sh
./start.sh
```

On a headless Linux server the browser open is skipped automatically if none is available. You can also run:

```bash
./start.sh --no-browser
```

### Bind somewhere other than localhost

Only do this on a trusted network. There is no login.

```bash
python -m app serve --host 0.0.0.0 --port 8765 --no-browser
```

or:

```bash
ATELIER_HOST=0.0.0.0 ATELIER_PORT=8765 ./start.sh --no-browser
```

## First start on a new machine

`start.ps1` / `start.bat` / `start.sh` run `python -m app onboard --first-run` once. It checks the CPU, RAM, GPU and free disk, picks the best local tools from `config/local-tools.json` (Ollama model by video memory, portable ComfyUI + FLUX.2 klein 4B, Wan 2.2 5B only on 8 GB+ / 32 GB RAM, Kokoro, Piper, faster-whisper), shows the plan with download sizes and installs only after a yes. The result is kept in `data/onboarding.json`; run it again any time:

```powershell
.venv\Scripts\python -m app onboard --dry-run      # plan only
.venv\Scripts\python -m app onboard                # plan, ask, install
.venv\Scripts\python -m app onboard --only llm,image --yes
```

## Add an OpenRouter key

1. Create a key at <https://openrouter.ai/keys>
2. Either paste it on the **Settings** page, or put it in `.env`:

```
OPENROUTER_API_KEY=sk-or-v1-...
```

Keys are stored in `.env` and/or `data/secrets.json` (both gitignored). The UI only shows a mask such as `sk-o…9f2a`.

Then open **Video**, click **Refresh** on the model list, pick a model, and submit. The server polls in the background, so you can close the tab.

## Add a fal.ai key

1. Create a key at <https://fal.ai/dashboard/keys>
2. Either paste it on **Settings** as provider id `fal`, or put it in `.env`:

```
FAL_KEY=...
```

`FAL_API_KEY` is accepted as an alias. Atelier calls `https://queue.fal.run/<model>` with `Authorization: Key …`, polls status, fetches the result, and downloads the MP4 into the gallery. The key is never logged or printed.

Shipped fal models (estimate → confirm uses the table below; overlay SKUs in `data/manual_models.json` if your contract differs):

| Model | Mode | Estimate |
|-------|------|----------|
| `minimax/h3-max-turbo/image-to-video` (default i2v) | image-to-video | **$0.015 / s** |
| `minimax/h3-max-turbo/text-to-video` | text-to-video | **$0.015 / s** |
| `minimax/h3-max/image-to-video` | image-to-video | **$0.03 / s** |
| `minimax/h3-max/text-to-video` | text-to-video | **$0.03 / s** |
| `fal-ai/wan/v2.2-5b/text-to-video/fast-wan` | text-to-video | $0.025 / video at 720p |
| `fal-ai/wan/v2.2-a14b/text-to-video/turbo` | text-to-video | $0.10 / video at 720p |
| `fal-ai/ltxv-13b-098-distilled/image-to-video` | image-to-video | $0.02 / s |

Hero beats on Montage use the project's video provider/model, so picking fal + H3 Max Turbo feeds the same estimate→confirm flow.

Compare i2v models from one gallery still:

```bash
python -m app bench-i2v --image ASSET_ID --runs 3 --out ./bench-i2v.csv
python -m app bench-i2v --image ./frame.png --models minimax/h3-max-turbo/image-to-video,fal-ai/ltxv-13b-098-distilled/image-to-video
```

The CSV columns are model, run, job_id, status, estimated/actual cost, latency, output path, error.

Still images use the same OpenRouter key. Open **Images**, refresh the catalogue (models that **output images**), and generate.

## Images

The **Images** tab and `python -m app image` generate stills.

- Catalogue: `GET /api/v1/models?output_modalities=image` (plus `/images/models` when present).
- Generate: `POST /api/v1/images` with `n`, `aspect_ratio` / `size`, `seed`, `negative_prompt`, and `input_references`. If that endpoint is missing (404), Atelier falls back to chat completions with `modalities: ["image","text"]`.
- Options: prompt, negative prompt (when the model allows it), aspect ratio/size, count, seed.
- Estimated cost is shown before generate when `pricing.image` or `pricing_skus` exist; billed cost is stored from `usage.cost` when the provider returns it.

Pluggable image backends use the same YAML generic-HTTP idea as video (`kind: generic_http_image`). Copy `config/providers/novita-image.example.yaml` to `data/providers/novita-image.yaml` after you confirm the Novita image fields. Image provider keys are per id (Novita image reuses `NOVITA_API_KEY`).

How many reference photos a still may carry: a model entry can declare `max_input_images` (for example `max_input_images: 1` next to `input_images: true` in the YAML). Without it Atelier assumes 4; with a cast, the location picture is dropped first when the limit is smaller than the number of characters.

## Consistency (Постоянство)

Reusable **Characters** and **Styles**: name, description, optional fixed seed, and 1…N reference photos. Stored under `data/characters/` and `data/styles/` (YAML + files).

When one is selected on Video or Images, Atelier prepends `[Character: …]` / `[Style: …]` to the prompt and sends the reference photos as input images to models that accept them, so the same hero/look stays consistent across stills (and as style references on video).

## Gallery

Every generated image and video is copied into `data/assets/` with metadata (prompt, model, provider, seed, character/style, cost, created_at, tags). The **Gallery** tab shows thumbnails with filter by type/tag/character, rename, tag, delete, download, upload of your own stills, and:

- **Use as first frame** / **Use as last frame** — prefills the Video form (`first_frame` for models such as tbc/mischief-1 that need an image)
- **Use as reference** — prefills the Images form as an input image

## Montage / Render studio

The **Montage** tab turns a script plus Gallery assets into a finished episode.

Target: **10–12 minute YouTube** cuts at **16:9 1080p**, plus a **9:16 Shorts** export. Each project is a folder `data/projects/<name>/` (`project.json` plus `hero/`, a frozen copy of the confirmed hero) so a twelve-minute episode can be edited and re-rendered.

### Narration (pluggable TTS)

Engines are optional extras. Atelier starts without them and the Montage tab shows **not installed** plus an install hint.

| Engine | Default? | Needs | Notes |
|--------|----------|--------|--------|
| **Kokoro-82M** | **yes** | `espeak-ng` + `pip install kokoro` | CPU. Default voice **`am_fenrir`**, English, speed **1.0**. Fallback voice **`bm_george`**. A 10–12 min episode is synthesized **per scene** (and long scenes are split further) so it stays on CPU. |
| **Piper** | fallback | `pip install piper-tts` + public-domain **`en_US-bryce-medium`** | Do **not** use or bundle `en_US-ryan` (CC BY-NC-SA). |
| **VibeVoice** | optional | GPU package *or* `VIBEVOICE_URL` | **Research-only license, needs GPU, max ~10 min.** Unverified in this build. Prefer Kokoro for long episodes. |
| **ElevenLabs** | no | API key (`ELEVENLABS_API_KEY` or Settings id `elevenlabs`) | Cloud. Same key pattern as video providers. |

Script input is plain text or markdown. A leading `# title` is the document title, not a scene — scenes start at `s01` from `##` headings, `---` rules, or `Scene:` labels, otherwise paragraphs. A 10–12 minute episode is narrated **scene by scene** on CPU (long scenes are chunked to ~90 words) so Kokoro never has to speak the whole cut in one call. Each chunk is cached under `data/cache/tts/` by text hash, then concatenated. Word timestamps come from **Kokoro `Result.tokens` start_ts/end_ts** (offsets accumulate across chunks). If tokens are missing, Atelier tries local **faster-whisper** (`pip install faster-whisper`), then even spreading with a warning flag. An `.srt` is written next to the WAV.

A starter script with character **EJ Bailey** is at `config/samples/ej-bailey-night-shift.md`.

### Timeline (ffmpeg)

Each scene is fitted to its narration length: stills get a Ken Burns pan/zoom; clips are trimmed, looped, or speed-ramped. **Every gallery asset on a scene is used** — narration time is split across them. Shots crossfade (clip lengths are extended so the 0.4s fade does not eat picture). If the picture is still shorter than the voice track, the **last frame is held**. Narration is never truncated. Optional grade LUT/presets (`steel_blue_night`, `warm_gold`, `bleach`, `teal_orange`), film grain, intro/outro cards, watermark, burned-in subtitles. Background music from the Gallery is ducked under narration. Loudness is normalized to **-14 LUFS**, then resampled to **48 kHz**.

**Auto-fill:** empty scenes can generate a still via the Images step (character/style consistency). Optionally animate that still with a video model. The cost estimate is shown first; nothing spends until you click **Confirm auto-fill**.

**AI polish** (OpenRouter text model you pick) suggests scene splits, shot/image prompts, and a YouTube title/description. It runs only when you click **AI polish**, and does not rewrite the project until **Apply polish**.

### Storyboard workflow

After Narrate, the unit of picture is a **beat** (one sentence or clause), not a scene. Old projects without `beats` still render with the v1.2 Ken Burns + xfade path.

1. **Storyboard** — deterministic split from word timestamps (merge < 1.2 s, split > 6 s at a comma or conjunction), then an OpenRouter text model (`openai/gpt-6-luna` by default) fills shot type, motion, overlay, SFX, and prompt as strict JSON. Invalid JSON is retried once, then a deterministic fallback is kept. A rule engine then forbids two identical shot sizes in a row, static holds over 8 s, and phone/screen copy inside the image prompt (that copy is an overlay).
2. **Hook Builder** — three cold-open variants (flash-forward, in medias res, contradiction), scored against the checklist in `docs/storytelling_method.md`. Apply one to prepend scene `s00-hook` with 1.5–3 s punch-in beats. The “A fictional story” disclaimer is a lower-third overlay, not spoken.
3. **Stills** — one new image about every two beats (`reuse_of` + a different crop/motion). Estimate → confirm. Negative prompt: `text, letters, watermark, logo, extra fingers, photoreal skin`. i2v is only for hero beats (`motion=i2v` or a hero flag), also estimate → confirm. Preview never runs i2v.
4. **Match Review** — a non-LLM linter plus optional vision review (`openai/gpt-6-luna` by default). Vision is paid: estimate first. Flags `match<3`, identity drift, and generated letters. A contact sheet PNG is written for the mute test.
5. **Beat render** — hard cuts snapped 0.15 s before word starts, motion presets (push-in, pan, punch-in, shake…), Pillow overlays (phone / time / day / lower third) using the bundled OFL font, CC0 SFX on the word (`adelay` + amix), music bed ducked about −20 dB with a `stop` cue for silence. Loudnorm stays **−14 LUFS**.
6. **Packaging check** — title, thumbnail concept, frame 1, and first spoken line, pass/fail.

Sample: `config/samples/episode1-excerpt.md` (about 76 s). Method: [`docs/storytelling_method.md`](docs/storytelling_method.md) (also linked from the Montage help).

```bash
python -m app storyboard night-shift-12
python -m app hook night-shift-12 --title "Apartment 3008" --thumbnail "phone on a dark nightstand"
python -m app review night-shift-12 --lint-only
```

Preview is a low-res quick render; Final is 1080p. Progress appears in the **Queue**. Outputs are saved to the Gallery with metadata.

### Install optional engines

**ffmpeg (required to actually cut video)**

- Linux: `sudo apt install ffmpeg`
- Windows: `winget install Gyan.FFmpeg` (or `choco install ffmpeg`)
- macOS: `brew install ffmpeg`

**Kokoro (default CPU voice: `am_fenrir`, speed 1.0)**

```bash
# Linux
sudo apt install espeak-ng
python -m pip install kokoro soundfile

# macOS
brew install espeak-ng
python -m pip install kokoro soundfile

# Windows: install eSpeak NG from https://github.com/espeak-ng/espeak-ng/releases
# (or: choco install espeak), then:
.venv\Scripts\python -m pip install kokoro soundfile
```

Use the **3.12 venv** (`python3.12 -m venv .venv`). Kokoro 0.9 does not install on Python 3.13. First run downloads the 82M weights. No GPU. If `am_fenrir` fails, Atelier retries **`bm_george`**, then Piper **`en_US-bryce-medium`**. The same `KPipeline` is reused across scenes for a given voice/language.

**Piper (public-domain fallback)**

```bash
python -m pip install piper-tts
# download en_US-bryce-medium.onnx + matching .json (public domain)
# Linux/macOS:
export PIPER_VOICE=/path/to/en_US-bryce-medium.onnx
# Windows (PowerShell):
$env:PIPER_VOICE="C:\voices\en_US-bryce-medium.onnx"
```

Do **not** download or set `en_US-ryan` — that voice is CC BY-NC-SA, is not bundled, and is rejected if selected.

**VibeVoice (optional, research-only)**

**Research-only license, needs GPU, max ~10 min.** Either install Microsoft’s `vibevoice` package locally, or run their Gradio/HTTP demo and set `VIBEVOICE_URL` in `.env`. This adapter is unverified in this workspace. For a 10–12 minute YouTube episode, stay on Kokoro and keep narration chunked per scene.

**ElevenLabs**

Paste a key on Settings as provider id `elevenlabs`, or set `ELEVENLABS_API_KEY` in `.env`. Never commit the key.

**Word alignment (optional)**

```bash
python -m pip install faster-whisper
```

Or extras: `pip install -e ".[tts-kokoro]"`, `".[tts-piper]"`, `".[align]"`.

## Writers room (Сценарий)

The **Сценарий** tab writes a whole series from one idea, before any image or video is made:

1. **Bible**: the world, the tone and every character (want, need, flaw, voice, what they never do). Heroes picked from the catalog keep their names and looks.
2. **Season outline**: exactly the requested number of episodes. In **serial** mode the season follows a three-act arc (turns at about 25%, 50% and 75%) and every episode ends on a cliffhanger. In **episodic** mode every episode is standalone and the characters never change (for example funny situations with the same cast).
3. **Pilot**: a 60-second spot to test the style. Send it to Montage, watch it, then approve it or send it back with notes. Notes become mandatory producer notes for everything written afterwards.
4. **Episodes**: written scene by scene (so small local models can handle long episodes), with quick checks for length, greeting and ending.
5. **To Montage**: each episode becomes a Montage project with its scenes split, the series style and the main hero locked.

Writing formats (horror narration, true story, micro-series, sitcom shorts, explainer, history POV, sleep story) are YAML files in `config/writing_formats/`. Copy one to `data/writing_formats/` with the same `id` to change it, or add your own.

Each series picks a writer tier: **Базов** (`openai/gpt-6-luna`), **Добър** (`anthropic/claude-sonnet-5.5`), **Фронтиър** (`anthropic/claude-opus-5.5`) or **Локален** (`ollama:gemma4:12b`), or its own model. The model behind each tier is set in Settings, so changing it there moves every series on that tier. By default the bible and the outline run one tier up: they are short but carry the story. „Обнови каталога“ in Settings loads the public OpenRouter model list (no key) and flags a tier whose model has disappeared. Projects that still name the retired `x-ai/grok-4-fast` or `x-ai/grok-2-vision-1212` are sent to `openai/gpt-6-luna`. A local model that does not fit the graphics card is retried on the CPU automatically (slower, but it runs).

Style references: in step „0 Референции“ (or `series refs`) drop liked videos into the series folder or paste a video or channel link, then „Анализирай“. Atelier turns each one into a transcript (`yt-dlp` captions or `faster-whisper`, both optional: `pip install yt-dlp faster-whisper`), words per minute, shot length and still frames, and condenses them into style notes that every later prompt follows. Only the style is imitated, never the content.

An agent can run the same flow from the CLI. See [docs/writers-room-agent.md](docs/writers-room-agent.md):

```bash
python -m app series formats
python -m app series new --title "Fox Tales" --format sitcom-shorts --episodes 8 --minutes 2 --cast pip --json
python -m app series generate fox-tales --stage bible
python -m app series generate fox-tales --stage outline
python -m app series generate fox-tales --stage pilot
python -m app series pilot-review fox-tales --approve
python -m app series generate fox-tales --stage episodes
python -m app series export fox-tales --episode 1
python -m app series set fox-tales --model ollama:gemma4:12b   # change the writer model later
python -m app series generate fox-tales --resume               # continue a run that stopped
```

A run that stops (error, closed server) keeps what it finished; „Продължи“ in the tab, or `--resume`, repeats the same request and skips the finished parts. A run started from the CLI shows as running in the tab too, and the other side refuses to start a second one on the same series.

## Your own photos and clips

- **Import:** upload in the Gallery, or `python -m app import clip1.mp4 photo.jpg song.mp3`.
- **As a Montage shot:** pick any gallery image or clip in the beat table's „кадър“ column; the renderer uses it instead of generating one (clips are sped, looped or trimmed to the line; photos get the beat's motion).
- **Join into one video:** in the Gallery press „+ Съедини“ on clips and photos in the order you want, then „Съедини“. Or from the CLI:

```bash
python -m app join --file intro.mp4 --file photo.jpg --asset <gallery-id> --aspect 9:16 --fade 0.5 --music song.mp3
```

Each piece is re-encoded to the same size (clips keep their whole frame on a black background), 30 fps and stereo 48 kHz; photos stay `--image-seconds` (default 4) with a slow zoom; `--no-audio` drops the clips' own sound. The result lands in the gallery.

## Animated cards and overlays (HyperFrames)

[HyperFrames](https://github.com/heygen-com/hyperframes) (Apache-2.0) renders an HTML/GSAP composition to video, frame by frame in headless Chrome, so the result is identical on every render. Atelier uses it for short animated titles, log cards and transparent overlays. It needs **Node.js 22+**. Atelier finds the HyperFrames skill launcher in `.agents/skills/hyperframes/` in any folder above it (or `$ATELIER_HYPERFRAMES_CLI`), and otherwise falls back to `npx hyperframes@0.10.2`.

Rendering is slow: about 25–30 s of wall time per second of 1080p video. Use it for cards and overlays, not whole episodes.

| Template | What it makes |
|---|---|
| `log-card` | A terminal log types line by line over a still with a slow push-in, scanlines and grain. |
| `title-card` | Kicker, big title, accent rule and subtitle, over a still or a dark ground. |
| `lower-third` | Name and role bar, rendered as a **transparent WebM** to lay over a clip. |

```bash
python -m app hf-templates
python -m app hf-card --template log-card --image axiom.png --focus 51,16 \
  --set "header=AXIOM v1.0 // HOUSEHOLD UNIT" --set "tag=LOG 0113" --lines-file log.txt
python -m app hf-card --template title-card --image ASSET_ID --set "title=Proposal 113" --duration 5
python -m app hf-card --template lower-third --set name=WREN --set "role=domestic model v7" --out wren.webm
python -m app hf-overlay --video clip.mp4 --overlay wren.webm --at 1.5 --out clip_named.mp4
python -m app hf-render path/to/any-hyperframes-project --variables '{"title":"Hi"}'
```

Each card is written as an editable HyperFrames project under `data/hyperframes/<time>-<template>/`. Use `--no-render` to only write it, edit `index.html` (or open it in HyperFrames Studio with `npx hyperframes preview`), then `hf-render` it. Finished MP4 cards go into the gallery tagged `hyperframes`, so they can be used as Montage shots. `--aspect 9:16` makes vertical cards for Shorts and Reels.

### Faster cards with Vork

[Vork](https://github.com/voyager-so/vork) is a GPU renderer for 2D motion graphics and 3D scenes written as scene JSON. On an RTX 2050 laptop it rendered a 4 s 1080p card in about 9 s, where HyperFrames took about 155 s.
- **When it is used**: `hf-card` uses Vork on its own for `title-card` and `lower-third` whenever it is installed (`--engine auto`, the default). For `log-card`, and when Vork is missing, it uses HyperFrames.
- **Choosing the engine**: `--engine vork` or `--engine hyperframes` picks one; the output says which engine ran.
- **Where it looks for Vork**: `$VORK_BIN`, then `Tools/vork/vork.exe` in a folder above this checkout (the kit layout), then `%LOCALAPPDATA%\Programs\vork\vork.exe`, then PATH.
- **Installing it**: the first-run setup offers it on machines with an NVIDIA GPU.
- **Output**: Vork cards are written as `scene.json` under `data/hyperframes/<time>-<template>-vork/`. The transparent lower third is a ProRes 4444 `.mov`, and `hf-overlay` accepts it like the WebM.
- **Font**: text uses Segoe UI (Cyrillic). Set `ATELIER_CARD_FONT` and `ATELIER_CARD_FONT_BOLD` to use other .ttf/.otf files.
- **Licence**: Vork is source-available. It is free (also commercially) during its research preview. Atelier only calls the unmodified binary and never bundles it.

## CLI (assistant bot)

```bash
source .venv/bin/activate   # Windows: .venv\Scripts\activate

python -m app models --provider openrouter
python -m app models --images --provider openrouter
python -m app generate --model google/veo-3.1 --prompt "Rain on a café window at night" --duration 8 --resolution 720p --aspect-ratio 16:9 --wait
python -m app image --model google/gemini-2.5-flash-image --prompt "The same hero in a doorway" --n 2 --aspect-ratio 16:9 --character ej-bailey --style wet-neon
python -m app gallery
python -m app narrate --text-file ./config/samples/ej-bailey-night-shift.md --engine kokoro --voice am_fenrir --project night-shift-12
python -m app render --project night-shift-12
python -m app render --project night-shift-12 --preview
python -m app render --project night-shift-12 --shorts
python -m app storyboard night-shift-12
python -m app hook night-shift-12 --title "Apartment 3008" --thumbnail "phone on a dark nightstand"
python -m app review night-shift-12 --lint-only
python -m app jobs
python -m app wait JOB_ID
python -m app cancel JOB_ID
python -m app retry JOB_ID
python -m app bench-i2v --image ./frame.png --runs 2 --provider fal
```

`--wait` polls until the video file is on disk and prints the output path and billed cost (default on for `narrate` / `render`). `--json` is available on `generate`, `image`, `jobs`, `wait`, `models`, `gallery`, `narrate`, `render`, and `bench-i2v`.

First/last frames:

```bash
python -m app generate --model alibaba/wan-2.7 --prompt "The character walks into the trees" --first-frame ./frame.png --wait
python -m app generate --model alibaba/wan-2.7 --prompt "…" --first-frame-asset ASSET_ID --wait
```

## Add a new provider

Architecture: every video backend implements the same adapter (`submit`, `poll`, `download`, `list_models`, `estimate_cost`, `cancel`). Image backends implement `list_models`, `estimate_cost`, `generate`. OpenRouter and fal.ai have first-class Python adapters. Most other HTTP APIs can be added **without code** via a YAML file.

1. Copy a template:

```bash
mkdir -p data/providers
cp config/providers/generic.example.yaml data/providers/myprovider.yaml
# verified Novita video is already shipped as config/providers/novita.yaml
# NVIDIA is an unverified local-NIM template only
```

2. Edit `id`, `base_url`, auth header, submit/poll paths, and JSON field mapping (`job_id`, `status`, `result_url`). For downloads of signed CDN URLs set `download.send_auth: false` — Atelier then **omits** the `Authorization` header.
3. Put the API key in Settings (provider id = YAML `id`) or in `.env`.
4. Restart Atelier. The new provider appears in the picker.

Shipped provider files:

| File | Status | Notes |
|------|--------|-------|
| `app/providers/fal.py` | **Verified against fal queue docs** (2026-11-13) | First-class adapter. `POST https://queue.fal.run/<model>`, `Authorization: Key $FAL_KEY`, poll `status_url`, GET result, download CDN MP4 **without** the key. |
| `config/providers/novita.yaml` | **Verified** (2026-11-13) | MiniMax-H3-Max / MiniMax-H3. `POST /v3/minimax-en/v2/video_generation`, poll `GET /v3/minimax-en/v2/query/video_generation/{task_id}`, result `task.content.url`. CDN download sends **no** auth header. |
| `config/providers/novita.example.yaml` | Retired | Old `/v3/async/<slug>` T2V models (Wan 2.2, Vidu Q3, Seedance 1.5, Kling v2.5, …) now return `FUSION_MODEL_NOT_FOUND`. Kept only so the old mapping can be unit-tested. Do not copy into `data/providers/`. |
| `config/providers/novita-image.example.yaml` | Unverified template | Still-image Novita mapping. Copy to `data/providers/` after you confirm fields. |
| `config/providers/nvidia.example.yaml` | Unverified **local NIM** template | Hosted `build.nvidia.com` video does **not** work with a normal `nvapi-` key (`cosmos3-nano` 404, NVCF status 410). Do not point this file at NVIDIA’s hosted APIs expecting Cosmos/Edify to succeed. Use it only for a self-hosted Visual GenAI NIM after you confirm the schema. |

You can also add **manual model entries** per video provider from Settings (id, durations, resolutions, aspect ratios including 16:9 and 9:16).

## Where files live

| Path | What |
|------|------|
| `.env` | Optional keys (gitignored) |
| `data/secrets.json` | Keys saved from the Settings page (gitignored, mode 0600) |
| `data/settings.json` | Output folder, spend caps, poll interval |
| `data/atelier.db` | Job history + gallery metadata (SQLite) |
| `data/output/` | Downloaded MP4s (configurable) |
| `data/assets/` | Gallery copies of generated images/videos plus uploads |
| `data/characters/` | Consistency characters (YAML + reference photos) |
| `data/styles/` | Consistency styles |
| `data/cache/` | Cached OpenRouter catalogues |
| `data/cache/tts/` | Narration WAV cache (engine/voice/hash) |
| `data/series/` | One folder per series: `series.json`, `bible.json`, `outline.json`, `pilot.md`, `episodes/eNN.md` |
| `data/writing_formats/` | Your own or changed writing formats (override `config/writing_formats/`) |
| `data/projects/` | One folder per project: `project.json` + `hero/` (locked hero copy) |
| `data/render/` | Working files for an episode (WAV, SRT, preview/final MP4, contact sheet) |
| `data/sfx/` | Runtime copies of CC0 procedural SFX (phone buzz, knock, bed) |
| `assets/sfx/` | Bundled CC0 SFX metadata; WAVs are synthesized on first run |
| `assets/fonts/` | OFL Atkinson Hyperlegible for overlays |
| `data/providers/*.yaml` | Extra enabled providers |
| `data/manual_models.json` | Manual video model entries |
| `data/uploads/` | Copies of first/last/style frames for retries |

## Cost estimates and spend caps

Before submit, Atelier tries to compute a USD estimate:

- Video: `pricing_skus` (per-second × duration, resolution-specific SKUs, cents → dollars). SKUs whose names contain `token` are **unknown**.
- Images: `architecture.pricing.image` × `n`, or image `pricing_skus`.

Token SKUs and missing price tables stay **unknown** until the job completes. After completion, the billed amount is stored from `usage.cost` when the provider returns it. Novita MiniMax H3 has no official per-second SKU in the API docs — the estimate stays unknown; prefer the post-job balance delta.

Optional per-job and daily USD caps in Settings block submission when the estimate would exceed them. If a cap is set and the estimate is unknown, submission is blocked by default.

## Polling and errors

The server polls every ~10s, backing off to 30s, until `completed`, `failed`, `cancelled`, `expired`, or the local timeout (default 45 minutes). OpenRouter 400 responses that list supported values are shown as-is. 401 = bad/missing key. 402 = insufficient credits. Content-policy failures are labelled as such.

Cancel on OpenRouter calls `DELETE` on the job URL. If the API returns 404 (no cancel endpoint), Atelier stops local polling and says so — the remote job may still finish and bill. fal cancel is `PUT` on the queue cancel URL.

## Tests

```bash
python -m pip install -r requirements.txt
python -m pytest
```

Tests mock HTTP, TTS, and ffmpeg. They do not call OpenRouter, fal.ai, Novita, NVIDIA, or ElevenLabs and they do not spend money. Optional engines are not required to run the suite.

## Бърз старт (български)

**Инсталация.** Нужен е **Python 3.12** (стават и 3.10/3.11). **Не 3.13** — Kokoro не се инсталира. Свалете тази папка на компютъра.

**Windows.** Двойно кликване на `start.bat` (или `.\start.ps1` в PowerShell). Скриптът търси Python 3.12 и предупреждава ако липсва **espeak-ng**. Първото пускане създава `.venv` и инсталира библиотеките, после отваря `http://127.0.0.1:8765/`.

**Linux (и macOS).** `chmod +x start.sh && ./start.sh`. На сървър без монитор: `./start.sh --no-browser`.

**Ключ за OpenRouter.** В Settings залепете ключа, или в `.env` сложете `OPENROUTER_API_KEY=...`. Същият ключ важи и за картини. Файлът е само на тази машина и е в `.gitignore`.

**Ключ за fal.ai.** `FAL_KEY` (или `FAL_API_KEY`). Queue API, i2v по подразбиране `minimax/h3-max-turbo/image-to-video` ($0.015/s). Ключът не се логва. Сравнение: `python -m app bench-i2v --image кадър.png --runs 3`.

**Видео.** Таб Video — промпт, модел, кадри. OpenRouter и fal.ai са вградени. Novita MiniMax H3 е включен като проверен YAML адаптер (`config/providers/novita.yaml`). NVIDIA hosted (build.nvidia.com) **не работи** с обикновен ключ — шаблонът е само за локален NIM.

**Картини.** Таб Images или `python -m app image --model … --prompt "…"`.

**Постоянство.** Таб със същия надпис: герои и стилове (име, описание, снимки, seed). Избраните се дописват към промпта.

**Галерия.** Всички генерирани кадри и видеа; качване на свои снимки; бутони „първи кадр / последен кадр / референс“.

**Монтаж.** Таб Montage: скрипт → глас (Kokoro `am_fenrir` по подразбиране, скорост 1.0; резерва `bm_george` и Piper `en_US-bryce-medium`) → **storyboard по beats** → ffmpeg 16:9 1080p или Shorts 9:16. Епизод 10–12 мин се чете **по сцени** на CPU. Герой в примера: **EJ Bailey**. Auto-fill, кадри по beats, vision review и AI polish харчат само след бутон. Метод: `docs/storytelling_method.md`.

```bash
python -m app narrate --text-file ./config/samples/ej-bailey-night-shift.md --engine kokoro --voice am_fenrir --project night-shift-12
python -m app render --project night-shift-12
```

**Двигатели (по желание).** Приложението тръгва и без тях. Linux: `sudo apt install ffmpeg espeak-ng` и `pip install kokoro`. Windows: `winget install Gyan.FFmpeg`, eSpeak NG, после `pip install kokoro`. Piper: само `en_US-bryce-medium` (public domain) — **не** `en_US-ryan` (CC BY-NC-SA). VibeVoice е по желание: research-only лиценз, GPU, максимум ~10 мин. ElevenLabs — ключ в Settings, никога в git.

**Нов провайдър.** Копирайте YAML от `config/providers/` в `data/providers/`, попълнете URL и полетата, рестартирайте. Старият Novita `/v3/async` е пенсиониран.

**CLI за бота.**

```bash
python -m app generate --model google/veo-3.1 --prompt "..." --wait
python -m app image --model google/gemini-2.5-flash-image --prompt "..." --n 1
python -m app narrate --text-file ./config/samples/ej-bailey-night-shift.md --engine kokoro --voice am_fenrir --project night-shift-12
python -m app render --project night-shift-12
```

**Къде са файловете.** Ключове: `.env` и `data/secrets.json`. История: `data/atelier.db`. Готовите видеа: `data/output/`. Галерия: `data/assets/`. Епизоди: `data/projects/`.
