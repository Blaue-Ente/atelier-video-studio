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
    reference_pngs: list[bytes],
) -> dict[str, Any]:
    """FLUX.2 klein text-to-image graph with every reference image fed in through ReferenceLatent.

    Each reference is encoded once and chained onto both the positive and the negative conditioning.
    Several references share the pixel budget: 0.5 MP each, 1.0 MP for a single one.
    """
    graph = workflow_for(spec, request, seed)
    megapixels = 0.5 if len(reference_pngs) >= 2 else 1.0
    positive = graph["7"]["inputs"]["positive"]
    negative = graph["7"]["inputs"]["negative"]
    for k, png in enumerate(reference_pngs):
        # Ids start with "ref" so they can never collide with the numbered nodes of workflow_for.
        load, scale, latent = f"ref{k}_load", f"ref{k}_scale", f"ref{k}_latent"
        graph[load] = {"class_type": "LoadImage", "inputs": {"image": reference_filename(png)}}
        graph[scale] = {
            "class_type": "ImageScaleToTotalPixels",
            "inputs": {"image": [load, 0], "upscale_method": "lanczos", "megapixels": megapixels, "resolution_steps": 16},
        }
        graph[latent] = {"class_type": "VAEEncode", "inputs": {"pixels": [scale, 0], "vae": ["3", 0]}}
        for side, conditioning in (("pos", positive), ("neg", negative)):
            node = f"ref{k}_{side}"
            graph[node] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": conditioning, "latent": [latent, 0]}}
            if side == "pos":
                positive = [node, 0]
            else:
                negative = [node, 0]
    graph["7"]["inputs"]["positive"] = positive
    graph["7"]["inputs"]["negative"] = negative
    return graph
