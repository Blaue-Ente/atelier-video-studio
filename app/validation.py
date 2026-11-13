from __future__ import annotations

from typing import Any

from app.errors import ValidationFailed
from app.schemas import GenerateRequest, ImageGenerateRequest, ImageModel, VideoModel


def validate_request(model: VideoModel, request: GenerateRequest) -> None:
    problems: list[str] = []
    supported: dict[str, Any] = {}

    if not (request.prompt or "").strip() and not request.first_frame and not request.last_frame:
        problems.append("A prompt is required unless the model can generate from images alone.")

    if request.duration is not None and model.supported_durations:
        allowed = _as_int_list(model.supported_durations)
        if request.duration not in allowed:
            problems.append(
                f"duration {request.duration} is not supported. Supported: {allowed}"
            )
            supported["durations"] = allowed

    if request.resolution and model.supported_resolutions:
        allowed = [str(x) for x in model.supported_resolutions]
        if request.resolution not in allowed:
            problems.append(
                f"resolution {request.resolution!r} is not supported. Supported: {allowed}"
            )
            supported["resolutions"] = allowed

    if request.aspect_ratio and model.supported_aspect_ratios:
        allowed = [str(x) for x in model.supported_aspect_ratios]
        if request.aspect_ratio not in allowed:
            problems.append(
                f"aspect_ratio {request.aspect_ratio!r} is not supported. Supported: {allowed}"
            )
            supported["aspect_ratios"] = allowed

    if request.size and model.supported_sizes:
        allowed = [str(x) for x in model.supported_sizes]
        if request.size not in allowed:
            problems.append(f"size {request.size!r} is not supported. Supported: {allowed}")
            supported["sizes"] = allowed

    frames_needed = []
    if request.first_frame:
        frames_needed.append("first_frame")
    if request.last_frame:
        frames_needed.append("last_frame")
    if frames_needed and model.supported_frame_images:
        allowed = [str(x) for x in model.supported_frame_images]
        missing = [frame for frame in frames_needed if frame not in allowed]
        if missing:
            problems.append(
                f"frame image type(s) {missing} are not supported. Supported: {allowed}"
            )
            supported["frame_images"] = allowed

    if request.seed is not None and model.seed is False:
        problems.append("This model does not support a seed.")

    if problems:
        raise ValidationFailed(" ".join(problems), supported=supported or None)


def validate_image_request(model: ImageModel, request: ImageGenerateRequest) -> None:
    problems: list[str] = []
    supported: dict[str, Any] = {}
    if not (request.prompt or "").strip() and not request.input_images:
        problems.append("A prompt is required unless you attach reference images.")
    n = int(request.n or 1)
    if n < 1:
        problems.append("Number of images must be at least 1.")
    if model.max_n and n > int(model.max_n):
        problems.append(f"This model allows at most {model.max_n} images per request.")
        supported["max_n"] = model.max_n
    if request.aspect_ratio and model.supported_aspect_ratios:
        allowed = [str(x) for x in model.supported_aspect_ratios]
        if request.aspect_ratio not in allowed:
            problems.append(
                f"aspect_ratio {request.aspect_ratio!r} is not supported. Supported: {allowed}"
            )
            supported["aspect_ratios"] = allowed
    if request.size and model.supported_sizes:
        allowed = [str(x) for x in model.supported_sizes]
        if request.size not in allowed:
            problems.append(f"size {request.size!r} is not supported. Supported: {allowed}")
            supported["sizes"] = allowed
    if request.seed is not None and model.seed is False:
        problems.append("This model does not support a seed.")
    if request.negative_prompt and model.negative_prompt is False:
        problems.append("This model does not support a negative prompt.")
    if request.input_images and model.input_images is False:
        problems.append("This model does not accept reference images.")
    if problems:
        raise ValidationFailed(" ".join(problems), supported=supported or None)


def _as_int_list(values: list[Any]) -> list[int]:
    out: list[int] = []
    for value in values:
        try:
            out.append(int(value))
        except (TypeError, ValueError):
            continue
    return out
