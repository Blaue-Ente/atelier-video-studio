# Changelog

## Unreleased

- **Publish folders**: every finished episode is copied automatically to `Videos\Atelier\<project>\Епизод NN - <title>\`, and clips to `Videos\Atelier\Клипове\<title>\`. Each folder holds:
  - the 16:9 video and a 9:16 vertical;
  - a 1280x720 thumbnail with the title;
  - `публикуване.txt`: title, description, YouTube chapters (3+, 10 s each), tags and an AI-content note;
  - `.srt` subtitles;
  - the music file;
  - `източници и лицензи.txt`.

  „Отвори папката“ buttons on projects and clips. Old projects: `python -m app publish --all` (`--clips` for clips). Setting `publish_dir`.
- **Clip publish folders also hold Shorts and a TikTok video**: `Shorts\` gets 2–3 vertical parts (20–59 s, the chorus first, then a bridge or verse, never overlapping) and `shorts.txt` with a title and description for each; `TikTok\` gets the whole song in 9:16 (at most 10 min) and `tiktok.txt` with a caption and hashtags. Both show the song text on screen unless the clip already does. CPU only; `--no-social` skips them.
- ffmpeg error messages with Cyrillic paths are decoded as UTF-8 instead of crashing the reader thread.
- **Клип** (music video mode, `docs/musicvideo.md`): a MeloForge song folder in, a clip out. Atelier listens to the song (beat grid, bars on the kick, energy, sections, lyric times via Whisper on the vocal stem aligned to the known lyrics), cuts on bar lines, lets the writer script every shot from the song as data, and renders with the song as the only sound and no drift. Modes A stills / B mixed (video in the choruses) / C all video; a budget turns the least important clips back into stills; nothing paid before confirmation. API `/api/musicvideo`, CLI `python -m app musicvideo`.
- The local writer tier defaults to `ollama:qwen2.5:7b` (`gemma4:12b` is no longer installed).

- New **Сценарий** tab (writers room): a whole series from one idea. It writes the bible, then the season outline, then a 60-second pilot for style approval, then the episodes scene by scene, and sends each to Montage as a ready project.
- Two modes: **serial** (three-act season arc, cliffhangers) and **episodic** (standalone episodes, characters never change).
- Seven writing formats as editable YAML (`config/writing_formats/`, overrides in `data/writing_formats/`).
- Works with cloud models or fully local `ollama:` models; new setting `writer_model`.
- Per-series settings (model, language, aspect, producer notes) in the tab and via `series set`.
- „Продължи“ / `series generate --resume` repeats the stopped request and skips finished parts; runs from the CLI and the server see each other.
- Local Ollama calls get a context window sized to the prompt (8k–32k tokens) instead of Ollama's small default; a model that does not fit the graphics card is retried on the CPU.
- **Join clips and photos** into one video (Gallery „+ Съедини“, `POST /api/join`, `python -m app join`): every piece is normalised to one size, frame rate and audio format; clips keep their whole frame and (optionally) their sound, photos get a slow Ken Burns move; cuts or crossfades; optional music under.
- **Your own media as Montage shots**: a „кадър“ column in the beat table (`PUT /api/projects/{name}/beats/{beat}/media`), and `python -m app import FILE...` to bring photos, clips and music into the gallery.
- **Style references** (step „0 Референции“, `series refs`): videos dropped in the series folder or links to videos/channels are turned into transcripts, pace and shot-length numbers and still frames, then into style notes every prompt follows (style only, never content). Optional tools: `yt-dlp`, `faster-whisper`.
- Writer tiers **Базов / Добър / Фронтиър / Локален** (models set in Settings, `series tiers`); bible and outline can run one tier up.
- „Обнови каталога“ loads the public OpenRouter model list and flags tier models that disappeared.
- `x-ai/grok-4-fast` and `x-ai/grok-2-vision-1212` were removed from OpenRouter: the defaults are now `openai/gpt-6-luna`, and saved projects naming the old ids are redirected.
- CLI `python -m app series …` for an AI agent, guide in `docs/writers-room-agent.md`.
- The CLI now prints UTF-8 even when its output is piped on Windows.
- Fix: the Montage storyboard was thrown away whenever the model wrote a side field loosely (e.g. `sfx` as a sentence), so stills were drawn from raw narration lines. Loose fields are now coerced and the storyboard kept.
- Stills: no forced "stylized" look or "photoreal skin" negative (the project style sets the look), no quoted dialogue in fallback prompts, and the locked hero's face only in beats that show the hero.
- Cloud image models without a negative-prompt field get Montage's default negatives as "Avoid: …" in the prompt.
- One still refused by a provider (e.g. a content filter) is skipped and reported; the episode's other stills are kept.
- Token-priced OpenRouter image estimates use ~4096 output tokens per image (measured), not 1670, which under-estimated by about 2.3x.

## 1.4.0

- fal.ai is a first-class video provider next to OpenRouter. Atelier submits to `https://queue.fal.run/<model>` with `Authorization: Key $FAL_KEY`, polls status, fetches the result, and stores the MP4 in the gallery.
- Key from `FAL_KEY` or alias `FAL_API_KEY`. Never logged or printed. CDN downloads omit the key.
- Models: default MiniMax H3 Max Turbo image-to-video and text-to-video; H3 Max i2v/t2v; Wan 2.2 5B Fast t2v; Wan 2.2 A14B Turbo t2v; LTX-Video 13B 0.9.8 distilled i2v.
- Price table for estimate→confirm (including Montage hero beats): H3 Max Turbo **$0.015/s**, H3 Max **$0.03/s**; Wan and LTX use listed fal rates and can be overlaid in `data/manual_models.json`.
- `python -m app bench-i2v` runs N identical i2v jobs per model from one gallery still and writes cost, latency, and output paths to CSV.
