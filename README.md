# Atelier

A small, private, **local-only** web app for AI video generation. It is meant for two users on Nikolay’s machines: Nikolay in a browser, and an assistant bot on the Linux box via the CLI.

Nothing is deployed to the cloud. The server binds to `127.0.0.1` by default. There are no accounts. API keys never leave this computer except as an `Authorization` header to the provider they belong to.

Default provider: **OpenRouter Video API**
<https://openrouter.ai/docs/guides/overview/multimodal/video-generation>

## Requirements

- Python 3.10+ (3.12 is fine)
- Windows, macOS, or Linux (including an Ubuntu server with CPU only — no GPU needed; generation runs at the provider)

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

## Add an OpenRouter key

1. Create a key at <https://openrouter.ai/keys>
2. Either paste it on the **Settings** page, or put it in `.env`:

```
OPENROUTER_API_KEY=sk-or-v1-...
```

Keys are stored in `.env` and/or `data/secrets.json` (both gitignored). The UI only shows a mask such as `sk-o…9f2a`.

Then open Generate, click **Refresh** on the model list, pick a model, and submit. The server polls in the background, so you can close the tab.

## CLI (assistant bot)

```bash
source .venv/bin/activate   # Windows: .venv\Scripts\activate

python -m app models --provider openrouter
python -m app generate --model google/veo-3.1 --prompt "Rain on a café window at night" --duration 8 --resolution 720p --aspect-ratio 16:9 --wait
python -m app jobs
python -m app wait JOB_ID
python -m app cancel JOB_ID
python -m app retry JOB_ID
```

`--wait` polls until the file is on disk and prints the output path and billed cost. `--json` is available on `generate`, `jobs`, `wait`, and `models`.

First/last frames:

```bash
python -m app generate --model alibaba/wan-2.7 --prompt "The character walks into the trees" --first-frame ./frame.png --wait
```

## Add a new provider

Architecture: every backend implements the same adapter (`submit`, `poll`, `download`, `list_models`, `estimate_cost`, `cancel`). OpenRouter is a real Python adapter. Most other HTTP APIs can be added **without code** via a YAML file.

1. Copy a template:

```bash
mkdir -p data/providers
cp config/providers/generic.example.yaml data/providers/myprovider.yaml
# or the Novita / NVIDIA templates — they are unverified
```

2. Edit `id`, `base_url`, auth header, submit/poll paths, and JSON field mapping (`job_id`, `status`, `result_url`).
3. Put the API key in Settings (provider id = YAML `id`) or in `.env`.
4. Restart Atelier. The new provider appears in the picker.

Shipped templates (clearly marked **unverified** — read the TODOs before spending money):

| File | What is confirmed | What is not |
|------|-------------------|-------------|
| `config/providers/novita.example.yaml` | Poll URL and status names from [Novita task-result docs](https://docs.novita.ai/api-reference/model-apis-task-result); example T2V path from a Novita blog post | Submit response field names, every model’s path, cancel |
| `config/providers/nvidia.example.yaml` | Self-hosted NIM has an [OpenAI-compatible video API](https://docs.nvidia.com/nim/visual-genai/latest/api/openai-video-generation.html) at `/v1/videos` | Exact request fields on *your* NIM; hosted NVCF on build.nvidia.com (different protocol, left as TODO) |

You can also add **manual model entries** per provider from Settings (id, durations, resolutions, aspect ratios including 16:9 and 9:16).

## Where files live

| Path | What |
|------|------|
| `.env` | Optional keys (gitignored) |
| `data/secrets.json` | Keys saved from the Settings page (gitignored, mode 0600) |
| `data/settings.json` | Output folder, spend caps, poll interval |
| `data/atelier.db` | Job history (SQLite) |
| `data/output/` | Downloaded MP4s (configurable) |
| `data/cache/` | Cached OpenRouter model catalogue |
| `data/providers/*.yaml` | Enabled extra providers |
| `data/manual_models.json` | Manual model entries |
| `data/uploads/` | Copies of first/last/style frames for retries |

## Cost estimates and spend caps

Before submit, Atelier reads the model’s `pricing_skus` and tries to compute a USD estimate (per-second × duration, resolution-specific SKUs, cents → dollars). SKUs whose names contain `token` (for example `video_tokens`) are shown as **unknown** — those cannot be estimated without usage that only exists after the job. After completion, the billed amount is stored from `usage.cost` when the provider returns it.

Optional per-job and daily USD caps in Settings block submission when the estimate would exceed them. If a cap is set and the estimate is unknown, submission is blocked by default.

## Polling and errors

The server polls every ~10s, backing off to 30s, until `completed`, `failed`, `cancelled`, `expired`, or the local timeout (default 45 minutes). OpenRouter 400 responses that list supported values are shown as-is. 401 = bad/missing key. 402 = insufficient credits. Content-policy failures are labelled as such.

Cancel calls `DELETE` on the OpenRouter job URL. If the API returns 404 (no cancel endpoint), Atelier stops local polling and says so — the remote job may still finish and bill.

## Tests

```bash
python -m pip install -r requirements.txt
python -m pytest
```

Tests mock HTTP. They do not call OpenRouter, Novita, or NVIDIA and they do not spend money.

## Бърз старт (български)

**Инсталация.** Нужен е Python 3.10+. Свалете тази папка на компютъра.

**Windows.** Двойно кликване на `start.bat` (или `.\start.ps1` в PowerShell). Първото пускане създава `.venv` и инсталира библиотеките, после отваря `http://127.0.0.1:8765/`.

**Linux (и macOS).** `chmod +x start.sh && ./start.sh`. На сървър без монитор: `./start.sh --no-browser`.

**Ключ за OpenRouter.** В Settings залепете ключа, или в `.env` сложете `OPENROUTER_API_KEY=...`. Файлът е само на тази машина и е в `.gitignore`.

**Нов провайдър.** Копирайте `config/providers/generic.example.yaml` като `data/providers/ime.yaml`, попълнете URL и полетата от документацията, рестартирайте. Шаблоните за Novita и NVIDIA са **непроверени** — има TODO вътре.

**CLI за бота.**

```bash
python -m app generate --model google/veo-3.1 --prompt "..." --wait
```

**Къде са файловете.** Ключове: `.env` и `data/secrets.json`. История: `data/atelier.db`. Готовите видеа: `data/output/`.
