"""2.5D parallax: a still becomes a short camera move with depth (near things move more than far things).

Depth comes from Depth Anything V2 Small (Apache-2.0, ~100 MB, Hugging Face cache). The warp runs in torch
(grid_sample), on the CPU by default so it never competes with other apps for a small graphics card.
"""

from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path
from typing import Callable

import numpy as np

DEPTH_MODEL = "depth-anything/Depth-Anything-V2-Small-hf"
MOVES = ("dolly_in", "truck_right", "dolly_out", "truck_left", "pedestal_up")

DepthFn = Callable[[np.ndarray], np.ndarray]  # RGB uint8 HxWx3 -> depth float 0..1 (1 = nearest)


def model_available() -> bool:
    """True when the depth model is already in the Hugging Face cache (nothing is downloaded here)."""
    try:
        from huggingface_hub import try_to_load_from_cache

        found = try_to_load_from_cache(DEPTH_MODEL, "config.json")
        return isinstance(found, str)
    except Exception:
        return False


class DepthEstimator:
    def __init__(self, device: str = "cpu") -> None:
        self.device = device
        self._model = None
        self._processor = None

    def _load(self) -> None:
        if self._model is None:
            from transformers import AutoImageProcessor, AutoModelForDepthEstimation

            self._processor = AutoImageProcessor.from_pretrained(DEPTH_MODEL, local_files_only=True)
            self._model = AutoModelForDepthEstimation.from_pretrained(DEPTH_MODEL, local_files_only=True)
            self._model.eval().to(self.device)

    def __call__(self, rgb: np.ndarray) -> np.ndarray:
        import torch
        from PIL import Image, ImageFilter

        self._load()
        image = Image.fromarray(rgb)
        with torch.no_grad():
            inputs = {k: v.to(self.device) for k, v in self._processor(images=image, return_tensors="pt").items()}
            pred = self._model(**inputs).predicted_depth
            depth = torch.nn.functional.interpolate(pred.unsqueeze(1), size=rgb.shape[:2], mode="bicubic",
                                                    align_corners=False)[0, 0].float().cpu().numpy()
        depth = (depth - depth.min()) / (depth.max() - depth.min() + 1e-6)
        # Soft edges: near objects should not tear away from the background.
        soft = Image.fromarray((depth * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(radius=max(2, rgb.shape[1] // 200)))
        return np.asarray(soft, dtype=np.float32) / 255.0


def move_for(index: int, kind: str = "") -> str:
    if kind in {"intro", "outro"}:
        return "dolly_in" if kind == "intro" else "dolly_out"
    return MOVES[index % len(MOVES)]


def render_parallax(
    image_path: Path,
    dest: Path,
    *,
    frames: int,
    width: int,
    height: int,
    fps: int = 30,
    move: str = "dolly_in",
    strength: float = 1.0,
    depth_fn: DepthFn | None = None,
    ffmpeg_binary: str = "ffmpeg",
    device: str = "cpu",
) -> Path:
    """Write `frames` frames of a depth-aware camera move over the still to dest (H.264, no audio)."""
    import torch
    from PIL import Image

    margin = 1.14  # a larger canvas, so moving never reveals an edge
    big_w, big_h = int(width * margin) // 2 * 2, int(height * margin) // 2 * 2
    img = Image.open(image_path).convert("RGB")
    # Cover-crop to the canvas aspect, then resize.
    scale = max(big_w / img.width, big_h / img.height)
    img = img.resize((max(big_w, round(img.width * scale)), max(big_h, round(img.height * scale))), Image.LANCZOS)
    left, top = (img.width - big_w) // 2, (img.height - big_h) // 2
    rgb = np.array(img.crop((left, top, left + big_w, top + big_h)))
    depth = (depth_fn or DepthEstimator(device))(rgb)

    src = torch.from_numpy(rgb).permute(2, 0, 1).float().unsqueeze(0).to(device)  # 1x3xHxW
    dep = torch.from_numpy(np.ascontiguousarray(depth)).float().to(device)
    ys, xs = torch.meshgrid(torch.arange(height, device=device, dtype=torch.float32),
                            torch.arange(width, device=device, dtype=torch.float32), indexing="ij")
    ox, oy = (big_w - width) / 2, (big_h - height) / 2
    # Depth seen from each output pixel (one fixed-point step is enough for these small moves).
    d = dep[(ys + oy).long().clamp(0, big_h - 1), (xs + ox).long().clamp(0, big_w - 1)]
    k = float(strength)
    proc = subprocess.Popen(
        [ffmpeg_binary, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
         "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
         str(dest)],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    try:
        for i in range(frames):
            t = i / max(1, frames - 1)
            ease = 0.5 - 0.5 * math.cos(math.pi * t)
            if move in ("dolly_in", "dolly_out"):
                e = ease if move == "dolly_in" else 1 - ease
                zoom = 1.0 + e * k * (0.025 + 0.085 * d)  # near things grow faster than far things
                sx = (xs - width / 2) / zoom + width / 2 + ox
                sy = (ys - height / 2) / zoom + height / 2 + oy
            elif move in ("truck_right", "truck_left"):
                sign = 1 if move == "truck_right" else -1
                shift = sign * (ease - 0.5) * k * (10 + 42 * d) * (width / 1280)
                sx, sy = xs + ox + shift, ys + oy
            else:  # pedestal_up
                shift = (0.5 - ease) * k * (8 + 30 * d) * (height / 720)
                sx, sy = xs + ox, ys + oy + shift
            grid = torch.stack(((sx / (big_w - 1)) * 2 - 1, (sy / (big_h - 1)) * 2 - 1), dim=-1).unsqueeze(0)
            frame = torch.nn.functional.grid_sample(src, grid, mode="bilinear", padding_mode="border",
                                                    align_corners=True)
            out = frame[0].permute(1, 2, 0).clamp(0, 255).to(torch.uint8).cpu().numpy()
            proc.stdin.write(out.tobytes())
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        if proc.wait() != 0:
            raise RuntimeError(f"ffmpeg failed while writing the parallax clip: {err[-400:]}")
    finally:
        if proc.poll() is None:
            proc.kill()
    return dest
