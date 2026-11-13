from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Any

from app.db import Database
from app.errors import AtelierError, ValidationFailed
from app.images import decode_data_url, mime_to_suffix, sniff_image_mime
from app.paths import Paths
from app.schemas import AssetRecord, JobRecord


class Gallery:
    def __init__(self, paths: Paths, db: Database) -> None:
        self.paths = paths
        self.db = db

    def list(self, **filters: Any) -> list[AssetRecord]:
        return self.db.list_assets(**filters)

    def get(self, asset_id: str) -> AssetRecord:
        asset = self.db.get_asset(asset_id)
        if not asset:
            raise AtelierError("Asset not found.", code="not_found", status_code=404)
        return asset

    def ingest_bytes(
        self,
        data: bytes,
        *,
        kind: str,
        mime: str | None = None,
        title: str = "",
        prompt: str = "",
        model: str = "",
        provider: str = "",
        seed: int | None = None,
        character_id: str | None = None,
        style_id: str | None = None,
        cost: float | None = None,
        tags: list[str] | None = None,
        source: str = "generated",
        job_id: str | None = None,
        extra: dict[str, Any] | None = None,
        suffix: str | None = None,
    ) -> AssetRecord:
        if not data:
            raise ValidationFailed("Cannot save an empty file into the gallery.")
        if not mime:
            if kind == "image":
                mime = sniff_image_mime(data)
            elif kind == "audio":
                mime = "audio/wav"
            else:
                mime = "video/mp4"
        suffix = suffix or mime_to_suffix(mime)
        asset_id = uuid.uuid4().hex[:12]
        dest = self.paths.assets_dir / f"{asset_id}{suffix}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        record = AssetRecord(
            id=asset_id,
            kind=kind,
            path=str(dest),
            title=title or "",
            prompt=prompt,
            model=model,
            provider=provider,
            seed=seed,
            character_id=character_id,
            style_id=style_id,
            cost=cost,
            tags=list(tags or []),
            source=source,
            job_id=job_id,
            extra=extra or {},
        )
        return self.db.insert_asset(record)

    def ingest_path(self, src: Path, **kwargs: Any) -> AssetRecord:
        if not src.is_file():
            raise ValidationFailed(f"File not found: {src}")
        return self.ingest_bytes(src.read_bytes(), suffix=src.suffix or None, **kwargs)

    def ingest_job_output(self, job: JobRecord, output_path: str, *, cost: float | None = None) -> AssetRecord | None:
        path = Path(output_path)
        if not path.is_file():
            return None
        params = {}
        try:
            import json

            params = json.loads(job.params_json or "{}")
        except json.JSONDecodeError:
            params = {}
        extra = {}
        try:
            import json

            extra = json.loads(job.extra_json or "{}")
        except json.JSONDecodeError:
            extra = {}
        kind = job.kind or "video"
        if kind in {"render", "video"}:
            kind, mime = "video", "video/mp4"
        elif kind in {"narrate", "audio"}:
            kind, mime = "audio", "audio/wav"
        else:
            mime = sniff_image_mime(path.read_bytes())
        return self.ingest_bytes(
            path.read_bytes(),
            kind=kind,
            mime=mime,
            suffix=path.suffix or None,
            title="",
            prompt=job.prompt,
            model=job.model,
            provider=job.provider,
            seed=params.get("seed"),
            character_id=params.get("character_id"),
            style_id=params.get("style_id"),
            cost=cost if cost is not None else job.actual_cost,
            tags=[],
            source="generated",
            job_id=job.id,
            extra={"estimate": extra.get("estimate")},
        )

    def upload_data_url(
        self,
        data_url: str,
        *,
        title: str = "",
        tags: list[str] | None = None,
        kind: str | None = "image",
    ) -> AssetRecord:
        data, mime = decode_data_url(data_url)
        if not kind:
            if (mime or "").startswith("video"):
                kind = "video"
            elif (mime or "").startswith("audio"):
                kind = "audio"
            else:
                kind = "image"
        return self.ingest_bytes(
            data,
            kind=kind,
            mime=mime,
            title=title,
            tags=tags or ["upload"],
            source="upload",
        )

    def update(self, asset_id: str, *, title: str | None = None, tags: list[str] | None = None) -> AssetRecord:
        fields: dict[str, Any] = {}
        if title is not None:
            fields["title"] = title
        if tags is not None:
            fields["tags"] = [str(t).strip() for t in tags if str(t).strip()]
        updated = self.db.update_asset(asset_id, **fields) if fields else self.db.get_asset(asset_id)
        if not updated:
            raise AtelierError("Asset not found.", code="not_found", status_code=404)
        return updated

    def delete(self, asset_id: str) -> None:
        asset = self.db.delete_asset(asset_id)
        if not asset:
            raise AtelierError("Asset not found.", code="not_found", status_code=404)
        path = Path(asset.path)
        if path.is_file() and self.paths.assets_dir.resolve() in path.resolve().parents:
            try:
                path.unlink()
            except OSError:
                pass

    def data_url(self, asset: AssetRecord) -> str:
        from app.images import file_to_data_url

        path = Path(asset.path)
        if asset.kind == "image":
            return file_to_data_url(path)
        if not path.is_file():
            raise ValidationFailed("Asset file is missing on disk.")
        raise ValidationFailed("Only still images can be used as frames or references.")

    def copy_to(self, asset: AssetRecord, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(asset.path, dest)
        return dest
