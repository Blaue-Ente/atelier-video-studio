from __future__ import annotations

import hashlib
from typing import Any

import httpx

from app.errors import ProviderError
from app.providers.comfyui import LocalImageSpec, workflow_for
from app.schemas import ImageGenerateRequest


def reference_filename(reference_png: bytes) -> str:
    """Stable ComfyUI input name for a reference image: the same bytes always map to the same file."""
    return f"atelier_ref_{hashlib.sha256(reference_png).hexdigest()[:16]}.png"


async def upload_reference(client: httpx.AsyncClient, base_url: str, reference_png: bytes) -> str:
    """Store the reference in ComfyUI's input folder and return its name for LoadImage."""
    name = reference_filename(reference_png)
    try:
        response = await client.post(
            f"{base_url}/upload/image",
            files={"image": (name, reference_png, "image/png")},
            data={"overwrite": "true", "type": "input"},
        )
        response.raise_for_status()
        return str(response.json().get("name") or name)
    except (httpx.HTTPError, ValueError) as exc:
        raise ProviderError(
            "ComfyUI не прие референтната снимка. Провери, че работи.", status_code=502, kind="provider"
        ) from exc


def reference_workflow(
    spec: LocalImageSpec,
    request: ImageGenerateRequest,
    seed: int,
    reference_png: bytes,
) -> dict[str, Any]:
    """FLUX.2 klein text-to-image graph with the reference image fed in through ReferenceLatent."""
    graph = workflow_for(spec, request, seed)
    graph["10"] = {"class_type": "LoadImage", "inputs": {"image": reference_filename(reference_png)}}
    graph["11"] = {
        "class_type": "ImageScaleToTotalPixels",
        "inputs": {"image": ["10", 0], "upscale_method": "lanczos", "megapixels": 1.0, "resolution_steps": 16},
    }
    graph["12"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["11", 0], "vae": ["3", 0]}}
    graph["13"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": ["4", 0], "latent": ["12", 0]}}
    graph["7"]["inputs"]["positive"] = ["13", 0]
    return graph
