from __future__ import annotations

import csv
import time
from pathlib import Path
from typing import Any

from app.errors import ValidationFailed
from app.gallery import Gallery
from app.images import sniff_image_mime
from app.providers.fal import catalog_i2v_ids
from app.runtime import Runtime


CSV_FIELDS = (
    "model",
    "run",
    "job_id",
    "status",
    "estimated_cost_usd",
    "actual_cost_usd",
    "latency_seconds",
    "output_path",
    "error",
)


async def run_bench_i2v(
    rt: Runtime,
    *,
    image: str,
    runs: int = 1,
    models: list[str] | None = None,
    provider: str = "fal",
    prompt: str = "Subtle camera push-in, natural motion, cinematic lighting.",
    duration: int = 5,
    resolution: str | None = None,
    aspect_ratio: str | None = None,
    out: Path | None = None,
    wait_timeout: float | None = None,
) -> list[dict[str, Any]]:
    """Run N identical image-to-video jobs per model and write a comparison CSV."""
    if runs < 1:
        raise ValidationFailed("bench-i2v --runs must be at least 1.")
    asset_id = _resolve_image_asset(rt.gallery, image)
    chosen = list(models or [])
    if not chosen:
        chosen = await _default_i2v_models(rt, provider)
    if not chosen:
        raise ValidationFailed("No image-to-video models to bench. Pass --models.")
    dest = out or (rt.settings.output_dir() / "bench-i2v.csv")
    dest.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    for model_id in chosen:
        for index in range(1, runs + 1):
            payload: dict[str, Any] = {
                "provider": provider,
                "model": model_id,
                "prompt": prompt,
                "duration": duration,
                "first_frame_asset_id": asset_id,
            }
            if resolution:
                payload["resolution"] = resolution
            if aspect_ratio:
                payload["aspect_ratio"] = aspect_ratio
            started = time.perf_counter()
            row: dict[str, Any] = {
                "model": model_id,
                "run": index,
                "job_id": "",
                "status": "failed",
                "estimated_cost_usd": "",
                "actual_cost_usd": "",
                "latency_seconds": "",
                "output_path": "",
                "error": "",
            }
            try:
                job = await rt.service.submit(payload)
                row["job_id"] = job.id
                if job.estimated_known and job.estimated_cost is not None:
                    row["estimated_cost_usd"] = f"{job.estimated_cost:.6f}"
                finished = await rt.worker.wait_for(job.id, timeout=wait_timeout)
                row["status"] = finished.status
                if finished.actual_cost is not None:
                    row["actual_cost_usd"] = f"{finished.actual_cost:.6f}"
                elif finished.estimated_known and finished.estimated_cost is not None:
                    row["actual_cost_usd"] = f"{finished.estimated_cost:.6f}"
                row["output_path"] = finished.output_path or ""
                row["error"] = finished.error_message or ""
            except Exception as exc:  # noqa: BLE001 — one failed run must not abort the CSV
                row["error"] = str(exc)
                row["status"] = "failed"
            row["latency_seconds"] = f"{time.perf_counter() - started:.3f}"
            rows.append(row)
    _write_csv(dest, rows)
    return rows


async def _default_i2v_models(rt: Runtime, provider: str) -> list[str]:
    if provider == "fal":
        return catalog_i2v_ids()
    listed = await rt.registry.list_models(provider)
    return [m.id for m in listed if "first_frame" in (m.supported_frame_images or [])]


def _resolve_image_asset(gallery: Gallery, image: str) -> str:
    text = (image or "").strip()
    if not text:
        raise ValidationFailed("Pass --image as a gallery asset id or a still-image path.")
    path = Path(text).expanduser()
    if path.is_file():
        return _ingest_still(gallery, path)
    asset = gallery.get(text)
    if asset.kind != "image":
        raise ValidationFailed(f"Asset {asset.id} is {asset.kind}, not an image.")
    return asset.id


def _ingest_still(gallery: Gallery, path: Path) -> str:
    data = path.read_bytes()
    mime = sniff_image_mime(data)
    asset = gallery.ingest_bytes(
        data,
        kind="image",
        mime=mime,
        title=path.name,
        source="upload",
        tags=["bench-i2v"],
    )
    return asset.id


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(CSV_FIELDS))
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in CSV_FIELDS})
