from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from app.schemas import (
    CancelResult,
    CostEstimate,
    GenerateRequest,
    ImageGenerateRequest,
    ImageGenerateResult,
    ImageModel,
    PollResult,
    SubmitResult,
    VideoModel,
)


@runtime_checkable
class VideoProvider(Protocol):
    """One backend that can submit, poll, download, and price video jobs."""

    id: str
    display_name: str
    docs_url: str
    unverified: bool

    def has_key(self) -> bool: ...

    async def list_models(self, *, force_refresh: bool = False) -> list[VideoModel]: ...

    async def get_model(self, model_id: str, *, force_refresh: bool = False) -> VideoModel | None: ...

    def estimate_cost(self, model: VideoModel, request: GenerateRequest) -> CostEstimate: ...

    async def submit(self, request: GenerateRequest) -> SubmitResult: ...

    async def poll(self, *, remote_id: str, polling_url: str | None) -> PollResult: ...

    async def download(
        self,
        *,
        remote_id: str,
        polling_url: str | None,
        dest: Path,
        urls: list[str] | None = None,
    ) -> Path: ...

    async def cancel(self, *, remote_id: str, polling_url: str | None) -> CancelResult: ...

    def supports_cancel(self) -> bool: ...

    def public_info(self) -> dict: ...


@runtime_checkable
class ImageProvider(Protocol):
    """One backend that can list image models, price, and generate stills."""

    id: str
    display_name: str
    docs_url: str
    unverified: bool

    def has_key(self) -> bool: ...

    async def list_models(self, *, force_refresh: bool = False) -> list[ImageModel]: ...

    async def get_model(self, model_id: str, *, force_refresh: bool = False) -> ImageModel | None: ...

    def estimate_cost(self, model: ImageModel, request: ImageGenerateRequest) -> CostEstimate: ...

    async def generate(self, request: ImageGenerateRequest) -> ImageGenerateResult: ...

    def public_info(self) -> dict: ...
