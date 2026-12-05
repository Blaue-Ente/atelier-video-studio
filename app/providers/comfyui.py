from __future__ import annotations

import asyncio
import os
import random
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app.errors import ProviderError
from app.schemas import (
    CostEstimate,
    ImageBytes,
    ImageGenerateRequest,
    ImageGenerateResult,
    ImageModel,
)

DEFAULT_COMFYUI_HOST = "http://127.0.0.1:8188"
POLL_INTERVAL_SECONDS = 2.0
JOB_TIMEOUT_SECONDS = 30 * 60
START_TIMEOUT_SECONDS = 180.0
# Portable ComfyUI folder that the setup put under data/comfyui.
DEFAULT_COMFYUI_DIR = Path(__file__).resolve().parents[2] / "data" / "comfyui" / "ComfyUI_windows_portable"


@dataclass(frozen=True)
class LocalImageSpec:
    """A model that ComfyUI loads from files in its models folders."""

    id: str
    name: str
    description: str
    workflow: str  # "flux2" or "checkpoint"
    files: dict[str, str]  # loader input name -> file name in the ComfyUI models folder
    steps: int
    cfg: float
    sampler: str
    scheduler: str
    negative_prompt: bool
    reference_images: bool = False
    max_references: int = 1


LOCAL_MODELS: dict[str, LocalImageSpec] = {
    "flux2-klein-4b": LocalImageSpec(
        id="flux2-klein-4b",
        name="FLUX.2 klein 4B (local)",
        description="Local FLUX.2 klein 4B on ComfyUI. Distilled, 4 steps, no negative prompt.",
        workflow="flux2",
        files={
            "unet_name": "flux-2-klein-4b.safetensors",
            "clip_name": "qwen_3_4b_fp4_flux2.safetensors",
            "vae_name": "flux2-vae.safetensors",
        },
        steps=4,
        cfg=1.0,
        sampler="euler",
        scheduler="simple",
        negative_prompt=False,
        reference_images=True,
        # Measured on an RTX 2050 4 GB (Dec 2026): three references (two characters + a location still) at
        # 0.5 MP each take about 55 s per 1280x720 still with ~3 GB VRAM free; characters stay apart.
        max_references=3,
    ),
    "realvisxl-lightning": LocalImageSpec(
        id="realvisxl-lightning",
        name="RealVisXL v5.0 Lightning fp16 (local)",
        description="Local photoreal SDXL checkpoint on ComfyUI. 6 steps with negative prompt.",
        workflow="checkpoint",
        files={"ckpt_name": "RealVisXL_V5.0_Lightning_fp16.safetensors"},
        steps=6,
        cfg=1.5,
        sampler="euler",
        scheduler="sgm_uniform",
        negative_prompt=True,
    ),
}

DEFAULT_LOCAL_MODEL = "flux2-klein-4b"
SUPPORTED_SIZES = ["1024x1024", "896x1152", "1152x896", "768x1344", "1344x768"]


def comfyui_base_url() -> str:
    return (os.environ.get("COMFYUI_HOST") or DEFAULT_COMFYUI_HOST).strip().rstrip("/")


def comfyui_dir() -> Path:
    return Path(os.environ.get("COMFYUI_DIR") or DEFAULT_COMFYUI_DIR)


def workflow_for(spec: LocalImageSpec, request: ImageGenerateRequest, seed: int) -> dict[str, Any]:
    width, height = _dimensions(request)
    negative = request.negative_prompt or ""
    if spec.workflow == "flux2":
        nodes: dict[str, Any] = {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": spec.files["unet_name"], "weight_dtype": "default"}},
            "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": spec.files["clip_name"], "type": "flux2", "device": "default"}},
            "3": {"class_type": "VAELoader", "inputs": {"vae_name": spec.files["vae_name"]}},
            "4": {"class_type": "CLIPTextEncode", "inputs": {"text": request.prompt, "clip": ["2", 0]}},
            "5": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["2", 0]}},
            "6": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        }
        model_ref, latent_ref = ["1", 0], ["6", 0]
        vae_ref = ["3", 0]
    else:
        nodes = {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": spec.files["ckpt_name"]}},
            "2": {"class_type": "CLIPTextEncode", "inputs": {"text": request.prompt, "clip": ["1", 1]}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["1", 1]}},
            "4": {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        }
        model_ref, latent_ref = ["1", 0], ["4", 0]
        vae_ref = ["1", 2]
    positive_ref = ["4", 0] if spec.workflow == "flux2" else ["2", 0]
    negative_ref = ["5", 0] if spec.workflow == "flux2" else ["3", 0]
    nodes["7"] = {
        "class_type": "KSampler",
        "inputs": {
            "seed": seed,
            "steps": spec.steps,
            "cfg": spec.cfg,
            "sampler_name": spec.sampler,
            "scheduler": spec.scheduler,
            "denoise": 1.0,
            "model": model_ref,
            "positive": positive_ref,
            "negative": negative_ref,
            "latent_image": latent_ref,
        },
    }
    nodes["8"] = {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": vae_ref}}
    nodes["9"] = {"class_type": "SaveImage", "inputs": {"filename_prefix": f"atelier_{uuid.uuid4().hex[:10]}", "images": ["8", 0]}}
    return nodes


def _dimensions(request: ImageGenerateRequest) -> tuple[int, int]:
    width = int(request.width or 1024)
    height = int(request.height or 1024)
    # Latent sizes must be multiples of 16 for both FLUX.2 and SDXL.
    return max(16, (width // 16) * 16), max(16, (height // 16) * 16)


class ComfyUIImageProvider:
    """Local image generation through a running ComfyUI server. No API key."""

    id = "comfyui"
    display_name = "ComfyUI (local)"
    docs_url = "https://docs.comfy.org/installation/comfyui_portable_windows"
    unverified = False

    def __init__(self, *, base_url: str | None = None, transport: Any = None) -> None:
        self.base_url = (base_url or comfyui_base_url()).rstrip("/")
        self._transport = transport
        self._start_lock = asyncio.Lock()

    def has_key(self) -> bool:
        return True

    def public_info(self) -> dict:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "docs_url": self.docs_url,
            "unverified": self.unverified,
            "kind": "comfyui_image",
            "modality": "image",
            "has_key": True,
            "base_url": self.base_url,
        }

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self._transport, timeout=timeout)

    async def _reachable(self) -> bool:
        try:
            async with self._client(3.0) as client:
                return (await client.get(f"{self.base_url}/system_stats")).status_code == 200
        except httpx.HTTPError:
            return False

    async def ensure_running(self) -> None:
        """Start the bundled portable ComfyUI in the background when it is not already up (one starter at a time)."""
        async with self._start_lock:
            await self._start_if_down()

    async def _start_if_down(self) -> None:
        if await self._reachable():
            return
        root = comfyui_dir()
        python = root / "python_embeded" / "python.exe"
        main = root / "ComfyUI" / "main.py"
        if not (python.is_file() and main.is_file()):
            raise ProviderError(
                f"ComfyUI is not running and is not installed at {root}. Set COMFYUI_DIR or start ComfyUI.",
                status_code=503,
                kind="provider",
            )
        port = str(httpx.URL(self.base_url).port or 8188)
        log = (root / "atelier-comfyui.log").open("ab")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            [str(python), "-s", str(main), "--listen", "127.0.0.1", "--port", port, "--disable-auto-launch"],
            cwd=str(main.parent),
            stdout=log,
            stderr=log,
            creationflags=flags,
        )
        log.close()  # the child process keeps its own handle
        waited = 0.0
        while waited < START_TIMEOUT_SECONDS:
            if await self._reachable():
                return
            await asyncio.sleep(2.0)
            waited += 2.0
        raise ProviderError("ComfyUI did not start within 3 minutes. See atelier-comfyui.log in the ComfyUI folder.", status_code=503, kind="provider")

    async def _installed_files(self) -> dict[str, set[str]]:
        """File names ComfyUI can see, per folder. Empty when the server is down."""
        found: dict[str, set[str]] = {}
        folders = {"ckpt_name": "checkpoints", "unet_name": "diffusion_models", "clip_name": "text_encoders", "vae_name": "vae"}
        try:
            async with self._client(10.0) as client:
                for key, folder in folders.items():
                    response = await client.get(f"{self.base_url}/models/{folder}")
                    if response.status_code == 200:
                        found[key] = set(response.json())
        except (httpx.HTTPError, ValueError):
            return {}
        return found

    async def list_models(self, *, force_refresh: bool = False) -> list[ImageModel]:
        installed = await self._installed_files()
        models: list[ImageModel] = []
        for spec in LOCAL_MODELS.values():
            present = None
            if installed:
                present = all(name in installed.get(key, set()) for key, name in spec.files.items())
            models.append(
                ImageModel(
                    id=spec.id,
                    name=spec.name,
                    provider=self.id,
                    description=spec.description,
                    supported_sizes=list(SUPPORTED_SIZES),
                    max_n=1,
                    negative_prompt=spec.negative_prompt,
                    seed=True,
                    input_images=spec.reference_images,
                    max_input_images=spec.max_references if spec.reference_images else None,
                    source="local",
                    # Reference photos are the character's face; style photos must not be sent as the reference.
                    extra={
                        "installed": present,
                        "files": spec.files,
                        "server": self.base_url,
                        "reference_scope": "character" if spec.reference_images else None,
                    },
                )
            )
        return models

    async def get_model(self, model_id: str, *, force_refresh: bool = False) -> ImageModel | None:
        for model in await self.list_models(force_refresh=force_refresh):
            if model.id == model_id:
                return model
        return None

    def estimate_cost(self, model: ImageModel, request: ImageGenerateRequest) -> CostEstimate:
        return CostEstimate(known=True, amount_usd=0.0, reason="Runs locally on ComfyUI. No provider charge.")

    async def generate(self, request: ImageGenerateRequest) -> ImageGenerateResult:
        spec = LOCAL_MODELS.get(request.model)
        if spec is None:
            raise ProviderError(f"Unknown local image model '{request.model}'.", status_code=404, kind="provider")
        await self.ensure_running()
        images: list[ImageBytes] = []
        base_seed = request.seed if request.seed is not None else random.randint(0, 2**31 - 1)
        for index in range(max(1, int(request.n or 1))):
            seed = base_seed + index
            images.append(await self._generate_one(spec, request, seed))
        return ImageGenerateResult(images=images, cost_usd=0.0, raw={"workflow": spec.workflow, "server": self.base_url})

    async def _generate_one(self, spec: LocalImageSpec, request: ImageGenerateRequest, seed: int) -> ImageBytes:
        # Local import: comfyui_reference imports this module, so a top-level import would be circular.
        from app.images import decode_data_url
        from app.providers.comfyui_reference import reference_workflow, upload_reference

        async with self._client(60.0) as client:
            if request.input_images and spec.reference_images:
                # Only a cast still sends several references (one per character); legacy requests use index 0.
                keep = spec.max_references if request.multi_reference else 1
                reference_pngs = [decode_data_url(url)[0] for url in request.input_images[:keep]]
                for reference_png in reference_pngs:
                    await upload_reference(client, self.base_url, reference_png)
                workflow = reference_workflow(spec, request, seed, reference_pngs)
            else:
                workflow = workflow_for(spec, request, seed)
            prompt_id = await self._submit(client, workflow)
            outputs = await self._wait(client, prompt_id)
            filename, subfolder = _first_image(outputs)
            response = await client.get(
                f"{self.base_url}/view",
                params={"filename": filename, "subfolder": subfolder, "type": "output"},
            )
            if response.status_code >= 400:
                raise ProviderError(f"ComfyUI image download failed (HTTP {response.status_code}).", status_code=502, kind="provider")
        return ImageBytes(data=response.content, mime="image/png", seed=seed)

    async def _submit(self, client: httpx.AsyncClient, workflow: dict[str, Any]) -> str:
        try:
            response = await client.post(f"{self.base_url}/prompt", json={"prompt": workflow})
        except httpx.HTTPError as exc:
            raise ProviderError(
                "ComfyUI is not reachable. Start ComfyUI (run_nvidia_gpu.bat) or set COMFYUI_HOST.",
                status_code=502,
                kind="provider",
            ) from exc
        if response.status_code >= 400:
            raise ProviderError(
                f"ComfyUI rejected the workflow (HTTP {response.status_code}): {response.text[:300]}",
                status_code=response.status_code,
                kind="provider",
            )
        data = response.json()
        if data.get("node_errors"):
            raise ProviderError(f"ComfyUI node error: {data['node_errors']}", status_code=400, kind="provider")
        return str(data["prompt_id"])

    async def _wait(self, client: httpx.AsyncClient, prompt_id: str) -> dict[str, Any]:
        waited = 0.0
        while waited < JOB_TIMEOUT_SECONDS:
            response = await client.get(f"{self.base_url}/history/{prompt_id}")
            history = response.json().get(prompt_id) if response.status_code == 200 else None
            if history:
                status = history.get("status") or {}
                if status.get("status_str") == "error":
                    raise ProviderError("ComfyUI failed while generating the image. Check the ComfyUI console.", status_code=502, kind="provider")
                if history.get("outputs"):
                    return history["outputs"]
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            waited += POLL_INTERVAL_SECONDS
        raise ProviderError("ComfyUI did not finish within 30 minutes.", status_code=504, kind="provider")


def _first_image(outputs: dict[str, Any]) -> tuple[str, str]:
    for node in outputs.values():
        for image in node.get("images", []) or []:
            return str(image["filename"]), str(image.get("subfolder") or "")
    raise ProviderError("ComfyUI finished without an image output.", status_code=502, kind="provider")
