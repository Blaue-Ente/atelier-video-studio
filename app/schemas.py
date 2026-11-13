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
        }
