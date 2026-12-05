"""Singing / speaking shots: a close-up face moved to the vocal stem by a lip-sync model chosen from a catalog.

Cloud models run on fal.ai (prices refreshed from fal's public model list). Local models are listed for
machines with a big enough graphics card; they are shown as not installed until an engine is set up.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx

from app.errors import ProviderError, ValidationFailed
from app.musicvideo.analysis import SongAnalysis
from app.musicvideo.shots import Shot

FAL_LIST = "https://fal.ai/api/models?keywords=lipsync&total=60"
FAL_QUEUE = "https://queue.fal.run"
FAL_UPLOAD = "https://rest.alpha.fal.ai/storage/upload/initiate?storage_type=fal-cdn-v3"


@dataclass
class LipsyncModel:
    id: str
    name: str
    provider: str  # fal | modal | local
    input: str  # video | image | any (a still goes as an image, a clip as a video)
    billing: str  # per_second | per_5_seconds | flat | per_minute
    price: float  # USD per unit of `billing`
    min_audio: float = 2.0
    max_seconds: float = 10.0
    min_gpu_gb: float = 0.0
    quality: str = ""
    note: str = ""
    extra: dict[str, Any] | None = None
    startup_usd: float = 0.0  # once per clip: waking a scaled-to-zero server

    def cost(self, seconds: float) -> float:
        seconds = max(seconds, self.min_audio)
        if self.billing == "per_5_seconds":
            return round(self.price * 5 * math.ceil(seconds / 5), 4)
        if self.billing == "flat":
            return round(self.price, 4)
        if self.billing == "per_minute":
            return round(self.price * seconds / 60, 4)
        return round(self.price * seconds, 4)


CATALOG: tuple[LipsyncModel, ...] = (
    LipsyncModel("fal-ai/kling-video/lipsync/audio-to-video", "Kling LipSync", "fal", "video", "per_5_seconds", 0.014,
                 2.0, 10.0, quality="добро", note="Най-евтин. Таксува се на парчета по 5 s. Видео 720p/1080p, 2–10 s."),
    LipsyncModel("minimax/h3-max/lip-sync/image-to-video", "MiniMax H3 Max Lip Sync (от снимка)", "fal", "image",
                 "per_second", 0.05, 5.0, 15.0, quality="добро", note="Съживява снимка. 480p $0.05/s, 768p $0.08/s.",
                 extra={"resolution": "480P"}),
    LipsyncModel("fal-ai/latentsync", "LatentSync", "fal", "video", "flat", 0.20, 2.0, 40.0, quality="много добро",
                 note="$0.20 до 40 s, отворен модел."),
    LipsyncModel("fal-ai/sync-lipsync/v2", "Sync Lipsync 2.0", "fal", "video", "per_minute", 3.0, 2.0, 60.0,
                 quality="отлично", note="$3 на минута."),
    # Measured on the server (v1.0.1, 480p): ~$0.153 for 5 s warm incl. CPU/RAM; a cold start adds ~$0.18.
    LipsyncModel("modal/infinitetalk", "InfiniteTalk (собствен, Modal)", "modal", "any", "per_second", 0.031,
                 2.0, 60.0, quality="много добро", startup_usd=0.18,
                 note="Собственият сървър на Modal, 480p, от снимка или видео, до 60 s. Влиза в лимита за Modal. "
                      "Първият кадър буди сървъра (~1 мин., ~$0.18); ако L40S е зает, чака 5–12 мин."),
    LipsyncModel("local/musetalk-1.5", "MuseTalk 1.5 (локално)", "local", "video", "flat", 0.0, 1.0, 600.0, 8.0,
                 quality="добро", note="Безплатно, ~8 GB видеокарта, лице до 256 px, MIT."),
    LipsyncModel("local/latentsync-1.5", "LatentSync 1.5 (локално)", "local", "video", "flat", 0.0, 1.0, 600.0, 10.0,
                 quality="много добро", note="Безплатно, 8–10 GB видеокарта; проверете лиценза."),
)
_PRICE = re.compile(r"\*\*\$([0-9.]+)\*\*")


def gpu_memory_gb() -> float | None:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return None
    try:
        out = subprocess.run([smi, "--query-gpu=memory.total", "--format=csv,noheader,nounits"], capture_output=True,
                             text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        return round(max(float(x) for x in out.stdout.split() if x.strip()) / 1024, 1)
    except Exception:
        return None


def _cache_file(paths) -> Path:
    return paths.cache_dir / "lipsync-prices.json"


def refresh_prices(paths, fetch=None) -> dict[str, float]:
    """First $ figure on each model's fal page (the 480p / base price). Kept in cache; old values survive a failure."""
    try:
        data = fetch() if fetch else httpx.get(FAL_LIST, timeout=30).json()
        items = data.get("items") or data.get("models") or []
    except Exception:
        return load_prices(paths)
    prices = load_prices(paths)
    for item in items:
        model_id = item.get("id") or item.get("endpointId")
        match = _PRICE.search(str(item.get("pricingInfoOverride") or ""))
        if model_id and match:
            prices[model_id] = float(match.group(1))
    target = _cache_file(paths)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"updated": time.strftime("%Y-%m-%d"), "prices": prices}, indent=1), encoding="utf-8")
    return prices


def load_prices(paths) -> dict[str, float]:
    try:
        return dict(json.loads(_cache_file(paths).read_text(encoding="utf-8")).get("prices") or {})
    except Exception:
        return {}


def lipsync_total(model: LipsyncModel, durations: list[float]) -> float:
    """Price of the singing shots of one clip: each shot, plus waking the server once."""
    if not durations:
        return 0.0
    return round(sum(model.cost(d) for d in durations) + model.startup_usd, 4)


def catalog(paths, *, gpu_gb: float | None = None, has_fal_key: bool = True,
            has_modal_lipsync_key: bool = False) -> list[dict[str, Any]]:
    """Every model, cheapest first, with whether it can run here and why not."""
    prices = load_prices(paths)
    out = []
    for model in CATALOG:
        item = asdict(model)
        if model.provider == "fal" and model.id in prices:
            item["price"] = prices[model.id] if model.billing != "per_minute" else item["price"]
        if model.provider == "local":
            item["available"] = False
            item["why_not"] = (f"нужна е видеокарта с поне {model.min_gpu_gb:g} GB (тук: {gpu_gb or '?'} GB)"
                               if (gpu_gb or 0) < model.min_gpu_gb else "двигателят още не е инсталиран")
        elif model.provider == "modal":
            item["available"] = has_modal_lipsync_key
            item["why_not"] = None if has_modal_lipsync_key else "няма ключ за собствения сървър (modal-lipsync)"
        else:
            item["available"] = has_fal_key
            item["why_not"] = None if has_fal_key else "няма ключ за fal.ai"
        item["example_5s_usd"] = LipsyncModel(**{**asdict(model), "price": item["price"]}).cost(5)
        out.append(item)
    return sorted(out, key=lambda m: (not m["available"], m["example_5s_usd"]))


def get_model(paths, model_id: str) -> LipsyncModel:
    prices = load_prices(paths)
    for model in CATALOG:
        if model.id == model_id:
            if model.provider == "fal" and model.id in prices and model.billing != "per_minute":
                return LipsyncModel(**{**asdict(model), "price": prices[model.id]})
            return model
    raise ValidationFailed(f"Unknown lip-sync model {model_id}.")


# ---------------------------------------------------------------- which shots sing

def mark_singing(shots: list[Shot], analysis: SongAnalysis, max_count: int = 6, max_seconds: float = 8.0) -> list[Shot]:
    """Pick sung lines (choruses first) and give each a close-up shot that lasts the whole line.
    Neighbouring shots of the same section are merged into it so the face is on screen while the line is sung."""
    lines = [(s, l) for s in analysis.sections for l in s.lines if l.end - l.start >= 1.2]
    lines.sort(key=lambda sl: (sl[0].kind != "chorus", -sl[1].confidence, sl[1].start))
    chosen = sorted(lines[:max(0, max_count)], key=lambda sl: sl[1].start)
    for section, line in chosen:
        inside = [s for s in shots if s.section_id == section.id and s.end > line.start + 0.1 and s.start < line.end - 0.1]
        if not inside or any(s.sing for s in inside):
            continue
        first, last = inside[0], inside[-1]
        while last.end - first.start > max_seconds and len(inside) > 1:
            inside.pop()
            last = inside[-1]
        if len(inside) > 1:
            first.end, first.bar_end = last.end, last.bar_end
            for gone in inside[1:]:
                shots.remove(gone)
        first.sing = True
        first.motion = "still"  # the lip-sync model makes it move
        first.lyrics = [line.text]
    for index, shot in enumerate(shots, 1):
        shot.id = f"sh{index:03d}"
    return shots


# ---------------------------------------------------------------- running a model

def _ff(ffmpeg_binary: str, *args: str) -> None:
    subprocess.run([ffmpeg_binary, "-y", "-v", "error", *args], check=True, capture_output=True,
                   creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)


def prepare_inputs(ffmpeg_binary: str, model: LipsyncModel, *, picture: Path, picture_is_video: bool, voice: Path,
                   start: float, seconds: float, aspect: str, work: Path) -> tuple[Path, Path]:
    """The face as an image or a 720p video of the shot's length, and the sung words cut from the vocal stem."""
    work.mkdir(parents=True, exist_ok=True)
    audio_seconds = max(seconds, model.min_audio)
    audio = work / "voice.wav"
    # Pad with silence when the model needs a longer clip than the line; the render keeps only the shot.
    _ff(ffmpeg_binary, "-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(voice), "-af",
        f"apad=whole_dur={audio_seconds:.3f}", "-ac", "1", "-ar", "44100", str(audio))
    size = "720:1280" if aspect == "9:16" else "1280:720"
    if model.input == "image" or (model.input == "any" and not picture_is_video):
        image = work / "face.jpg"
        source = ["-ss", "0", "-i", str(picture)] if picture_is_video else ["-i", str(picture)]
        _ff(ffmpeg_binary, *source, "-frames:v", "1", "-vf", f"scale={size}:force_original_aspect_ratio=increase,"
            f"crop={size}", "-q:v", "3", str(image))
        return image, audio
    video = work / "face.mp4"
    length = min(max(audio_seconds, 2.0), model.max_seconds)
    if picture_is_video:
        src = ["-i", str(picture)]
        vf = f"scale={size}:force_original_aspect_ratio=increase,crop={size},fps=25,tpad=stop_mode=clone:stop_duration=20"
    else:
        frames = int(length * 25)
        src = ["-loop", "1", "-i", str(picture)]
        vf = (f"scale={size}:force_original_aspect_ratio=increase,crop={size},"
              f"zoompan=z='1+0.04*on/{frames}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={size.replace(':', 'x')}:fps=25")
    _ff(ffmpeg_binary, *src, "-vf", vf, "-t", f"{length:.3f}", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        str(video))
    return video, audio


class FalLipsync:
    def __init__(self, key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not key:
            raise ProviderError("Няма ключ за fal.ai.", kind="auth", status_code=401)
        self.key = key
        self.transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=httpx.Timeout(120, connect=30), transport=self.transport)

    async def _upload(self, client: httpx.AsyncClient, path: Path, mime: str) -> str:
        init = await client.post(FAL_UPLOAD, headers={"Authorization": f"Key {self.key}"},
                                 json={"content_type": mime, "file_name": path.name})
        init.raise_for_status()
        info = init.json()
        put = await client.put(info["upload_url"], content=path.read_bytes(), headers={"Content-Type": mime})
        put.raise_for_status()
        return info["file_url"]

    async def run(self, model: LipsyncModel, picture: Path, audio: Path, dest: Path, *, timeout: float = 1200) -> Path:
        headers = {"Authorization": f"Key {self.key}"}
        async with self._client() as client:
            audio_url = await self._upload(client, audio, "audio/wav")
            if model.input == "image":
                body = {"image_url": await self._upload(client, picture, "image/jpeg"), "audio_url": audio_url,
                        **(model.extra or {})}
            else:
                body = {"video_url": await self._upload(client, picture, "video/mp4"), "audio_url": audio_url}
            submitted = await client.post(f"{FAL_QUEUE}/{model.id}", headers=headers, json=body)
            if submitted.status_code >= 400:
                raise ProviderError(f"{model.name}: {submitted.text[:300]}", kind="provider",
                                    status_code=submitted.status_code)
            job = submitted.json()
            deadline = time.monotonic() + timeout
            while True:
                await asyncio.sleep(4)
                state = (await client.get(job["status_url"], headers=headers)).json()
                if state.get("status") == "COMPLETED":
                    break
                if state.get("status") not in ("IN_QUEUE", "IN_PROGRESS") or time.monotonic() > deadline:
                    raise ProviderError(f"{model.name}: {json.dumps(state)[:300]}", kind="provider")
            result = (await client.get(job["response_url"], headers=headers)).json()
            url = ((result.get("video") or {}).get("url")) if isinstance(result, dict) else None
            if not url:
                raise ProviderError(f"{model.name} returned no video: {json.dumps(result)[:300]}", kind="provider")
            dest.parent.mkdir(parents=True, exist_ok=True)
            async with client.stream("GET", url) as response:  # CDN link: no key sent
                response.raise_for_status()
                with dest.open("wb") as handle:
                    async for chunk in response.aiter_bytes():
                        handle.write(chunk)
        return dest


MODAL_LIPSYNC_URL = "https://healthyaicreations--lipsync-api.us-east.modal.run"
# GPU seconds per second of 480p output, and loading the model on a cold start (measured on v1.0.1).
_MODAL_GPU_PER_SECOND = 48.0
_MODAL_COLD_START = 63.0


def modal_lipsync_url() -> str:
    return (os.environ.get("MODAL_LIPSYNC_BASE_URL") or MODAL_LIPSYNC_URL).rstrip("/")


def _audio_seconds(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except (wave.Error, OSError, EOFError):
        return 10.0


class ModalLipsync:
    """The own InfiniteTalk server on Modal. Every job is checked against the shared monthly Modal limit
    before it is sent, and recorded in the ledger while it may hold the GPU."""

    def __init__(self, key: str, *, base_url: str | None = None, aspect: str = "16:9",
                 transport: httpx.AsyncBaseTransport | None = None, poll_seconds: float = 5.0) -> None:
        if not key:
            raise ProviderError("Няма ключ за собствения lip-sync сървър (modal-lipsync).", kind="auth",
                                status_code=401)
        self.key = key
        self.base_url = (base_url or modal_lipsync_url()).rstrip("/")
        self.aspect = aspect if aspect in ("9:16", "16:9", "1:1") else "16:9"
        self.transport = transport
        self.poll_seconds = poll_seconds

    async def run(self, model: LipsyncModel, picture: Path, audio: Path, dest: Path, *, timeout: float = 2400) -> Path:
        from app import modal_budget

        seconds = _audio_seconds(audio)
        try:
            entry = modal_budget.start("lipsync", _MODAL_COLD_START + _MODAL_GPU_PER_SECOND * seconds, app="atelier",
                                       ref=f"lipsync {dest.parent.name}")
        except modal_budget.BudgetExceeded as exc:
            raise ProviderError(str(exc), kind="budget", status_code=402) from exc
        try:
            return await self._run(model, picture, audio, dest, timeout)
        finally:
            modal_budget.finish(entry)

    async def _run(self, model: LipsyncModel, picture: Path, audio: Path, dest: Path, timeout: float) -> Path:
        headers = {"Authorization": f"Bearer {self.key}"}
        face = "video_base64" if picture.suffix.lower() in (".mp4", ".mov", ".webm") else "image_base64"
        body = {face: base64.b64encode(picture.read_bytes()).decode("ascii"),
                "audio_base64": base64.b64encode(audio.read_bytes()).decode("ascii"),
                "resolution": "480p", "aspect": self.aspect, "fps": 25, "with_audio": False}
        async with httpx.AsyncClient(base_url=self.base_url, timeout=httpx.Timeout(120, connect=30),
                                     transport=self.transport) as client:
            submitted = await client.post("/v1/lipsync/generate", headers=headers, json=body)
            if submitted.status_code >= 400:
                raise ProviderError(f"{model.name}: {submitted.text[:300]}", kind="provider",
                                    status_code=submitted.status_code)
            job_id = submitted.json()["job_id"]
            deadline = time.monotonic() + timeout  # a busy L40S can keep the job queued for minutes
            while True:
                await asyncio.sleep(self.poll_seconds)
                state = (await client.get(f"/v1/lipsync/jobs/{job_id}", headers=headers)).json()
                if state.get("status") == "completed":
                    break
                if state.get("status") not in ("queued", "running") or time.monotonic() > deadline:
                    raise ProviderError(f"{model.name}: {state.get('error') or json.dumps(state)[:300]}",
                                        kind="provider")
            url = state.get("video_url")
            if not url:
                raise ProviderError(f"{model.name} returned no video.", kind="provider")
            dest.parent.mkdir(parents=True, exist_ok=True)
            async with client.stream("GET", url, headers=headers) as response:  # same server: the key is needed
                response.raise_for_status()
                with dest.open("wb") as handle:
                    async for chunk in response.aiter_bytes():
                        handle.write(chunk)
        return dest
