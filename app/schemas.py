from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

JobStatus = Literal[
    "queued",
    "pending",
    "in_progress",
    "completed",
    "failed",
    "cancelled",
    "expired",
]

TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "expired"})
ACTIVE_STATUSES = frozenset({"queued", "pending", "in_progress"})


@dataclass
class VideoModel:
    id: str
    name: str
    provider: str
    description: str = ""
    supported_durations: list[int] = field(default_factory=list)
    supported_resolutions: list[str] = field(default_factory=list)
    supported_aspect_ratios: list[str] = field(default_factory=list)
    supported_sizes: list[str] = field(default_factory=list)
    supported_frame_images: list[str] = field(default_factory=list)
    pricing_skus: dict[str, Any] = field(default_factory=dict)
    allowed_passthrough_parameters: list[str] = field(default_factory=list)
    generate_audio: bool | None = None
    seed: bool | None = None
    source: str = "live"
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VideoModel:
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        payload = {k: v for k, v in data.items() if k in known}
        extra = {k: v for k, v in data.items() if k not in known}
        payload.setdefault("extra", {})
        payload["extra"].update(extra)
        payload.setdefault("provider", data.get("provider", ""))
        payload.setdefault("id", str(data.get("id", "")))
        payload.setdefault("name", str(data.get("name") or data.get("id") or "Unnamed model"))
        return cls(**payload)


@dataclass
class CostEstimate:
    known: bool
    amount_usd: float | None
    currency: str = "USD"
    sku_used: str | None = None
    reason: str | None = None
    components: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "known": self.known,
            "amount_usd": self.amount_usd,
            "currency": self.currency,
            "sku_used": self.sku_used,
            "reason": self.reason,
            "display": None if not self.known else self.amount_usd,
            "label": "unknown" if not self.known else None,
            "components": self.components,
        }


@dataclass
class FrameImage:
    frame_type: Literal["first_frame", "last_frame"]
    data_url: str


@dataclass
class GenerateRequest:
    provider: str
    model: str
    prompt: str
    duration: int | None = None
    resolution: str | None = None
    aspect_ratio: str | None = None
    size: str | None = None
    generate_audio: bool | None = None
    seed: int | None = None
    first_frame: str | None = None
    last_frame: str | None = None
    style_references: list[str] = field(default_factory=list)
    provider_options: dict[str, Any] | None = None
    character_id: str | None = None
    style_id: str | None = None
    first_frame_asset_id: str | None = None
    last_frame_asset_id: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "prompt": self.prompt,
            "duration": self.duration,
            "resolution": self.resolution,
            "aspect_ratio": self.aspect_ratio,
            "size": self.size,
            "generate_audio": self.generate_audio,
            "seed": self.seed,
            "has_first_frame": bool(self.first_frame),
            "has_last_frame": bool(self.last_frame),
            "style_reference_count": len(self.style_references),
            "provider_options": self.provider_options,
            "character_id": self.character_id,
            "style_id": self.style_id,
            "first_frame_asset_id": self.first_frame_asset_id,
            "last_frame_asset_id": self.last_frame_asset_id,
        }


@dataclass
class SubmitResult:
    remote_id: str
    status: str
    polling_url: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PollResult:
    status: str
    unsigned_urls: list[str] = field(default_factory=list)
    content_url: str | None = None
    cost_usd: float | None = None
    error: str | None = None
    progress: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    generation_id: str | None = None

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


@dataclass
class CancelResult:
    ok: bool
    supported: bool
    status: str | None = None
    message: str = ""


@dataclass
class JobRecord:
    id: str
    provider: str
    model: str
    prompt: str
    status: str
    params_json: str
    remote_job_id: str | None = None
    polling_url: str | None = None
    error_message: str | None = None
    estimated_cost: float | None = None
    estimated_known: int = 0
    actual_cost: float | None = None
    output_path: str | None = None
    created_at: str = ""
    updated_at: str = ""
    completed_at: str | None = None
    parent_job_id: str | None = None
    extra_json: str = "{}"
    poll_count: int = 0
    kind: str = "video"

    def to_public_dict(self) -> dict[str, Any]:
        import json
        from pathlib import Path

        params = json.loads(self.params_json or "{}")
        extra = json.loads(self.extra_json or "{}")
        filename = Path(self.output_path).name if self.output_path else None
        return {
            "id": self.id,
            "provider": self.provider,
            "model": self.model,
            "prompt": self.prompt,
            "status": self.status,
            "params": params,
            "remote_job_id": self.remote_job_id,
            "error_message": self.error_message,
            "estimated_cost": self.estimated_cost if self.estimated_known else None,
            "estimated_known": bool(self.estimated_known),
            "actual_cost": self.actual_cost,
            "output_path": self.output_path,
            "filename": filename,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "completed_at": self.completed_at,
            "parent_job_id": self.parent_job_id,
            "has_video": bool(self.output_path),
            "extra": extra,
            "poll_count": self.poll_count,
            "kind": self.kind or "video",
        }


@dataclass
class ImageModel:
    id: str
    name: str
    provider: str
    description: str = ""
    supported_aspect_ratios: list[str] = field(default_factory=list)
    supported_sizes: list[str] = field(default_factory=list)
    supported_resolutions: list[str] = field(default_factory=list)
    max_n: int = 4
    negative_prompt: bool | None = None
    seed: bool | None = None
    input_images: bool | None = None
    max_input_images: int | None = None
    pricing_skus: dict[str, Any] = field(default_factory=dict)
    source: str = "live"
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ImageModel:
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        payload = {k: v for k, v in data.items() if k in known}
        extra = {k: v for k, v in data.items() if k not in known}
        payload.setdefault("extra", {})
        payload["extra"].update(extra)
        payload.setdefault("provider", data.get("provider", ""))
        payload.setdefault("id", str(data.get("id", "")))
        payload.setdefault("name", str(data.get("name") or data.get("id") or "Unnamed model"))
        if payload.get("max_n") in (None, ""):
            payload["max_n"] = 4
        return cls(**payload)


@dataclass
class ImageGenerateRequest:
    provider: str
    model: str
    prompt: str
    negative_prompt: str | None = None
    n: int = 1
    aspect_ratio: str | None = None
    size: str | None = None
    resolution: str | None = None
    seed: int | None = None
    input_images: list[str] = field(default_factory=list)
    provider_options: dict[str, Any] | None = None
    character_id: str | None = None
    style_id: str | None = None
    width: int | None = None
    height: int | None = None
    project: str | None = None
    refs_trimmed: bool = False
    # True only for a cast still: each reference is a different character or the location. Legacy requests
    # keep their old behaviour (a local model uses the first image only).
    multi_reference: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "prompt": self.prompt,
            "negative_prompt": self.negative_prompt,
            "project": self.project,
            "n": self.n,
            "aspect_ratio": self.aspect_ratio,
            "size": self.size,
            "resolution": self.resolution,
            "seed": self.seed,
            "input_image_count": len(self.input_images),
            "provider_options": self.provider_options,
            "character_id": self.character_id,
            "style_id": self.style_id,
            "width": self.width,
            "height": self.height,
            "refs_trimmed": self.refs_trimmed,
        }


@dataclass
class ImageBytes:
    data: bytes
    mime: str = "image/png"
    url: str | None = None
    seed: int | None = None


@dataclass
class ImageGenerateResult:
    images: list[ImageBytes] = field(default_factory=list)
    cost_usd: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class AssetRecord:
    id: str
    kind: str
    path: str
    title: str = ""
    prompt: str = ""
    model: str = ""
    provider: str = ""
    seed: int | None = None
    character_id: str | None = None
    style_id: str | None = None
    cost: float | None = None
    created_at: str = ""
    tags: list[str] = field(default_factory=list)
    source: str = "generated"
    job_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_public_dict(self) -> dict[str, Any]:
        from pathlib import Path

        return {
            "id": self.id,
            "kind": self.kind,
            "path": self.path,
            "filename": Path(self.path).name if self.path else None,
            "title": self.title,
            "prompt": self.prompt,
            "model": self.model,
            "provider": self.provider,
            "seed": self.seed,
            "character_id": self.character_id,
            "style_id": self.style_id,
            "cost": self.cost,
            "created_at": self.created_at,
            "tags": list(self.tags),
            "source": self.source,
            "job_id": self.job_id,
            "extra": self.extra,
            "file_url": f"/api/assets/{self.id}/file",
            "download_url": f"/api/assets/{self.id}/download",
        }


@dataclass
class ConsistencyEntity:
    id: str
    name: str
    description: str = ""
    seed: int | None = None
    image_paths: list[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    kind: str = "character"
    profile: dict[str, Any] = field(default_factory=dict)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "seed": self.seed,
            "image_paths": list(self.image_paths),
            "image_count": len(self.image_paths),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "kind": self.kind,
            "profile": dict(self.profile),
            "image_urls": [
                f"/api/consistency/{self.kind}s/{self.id}/images/{index}"
                for index, _ in enumerate(self.image_paths)
            ],
        }
