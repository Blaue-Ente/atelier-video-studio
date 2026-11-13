from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from app.schemas import AssetRecord, JobRecord

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    remote_job_id TEXT,
    polling_url TEXT,
    error_message TEXT,
    estimated_cost REAL,
    estimated_known INTEGER NOT NULL DEFAULT 0,
    actual_cost REAL,
    output_path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    parent_job_id TEXT,
    extra_json TEXT NOT NULL DEFAULT '{}',
    poll_count INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'video'
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at);

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    prompt TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    seed INTEGER,
    character_id TEXT,
    style_id TEXT,
    cost REAL,
    created_at TEXT NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'generated',
    job_id TEXT,
    extra_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_assets_created ON assets(created_at);
CREATE INDEX IF NOT EXISTS idx_assets_kind ON assets(kind);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(SCHEMA)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
            if "kind" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN kind TEXT NOT NULL DEFAULT 'video'")

    def insert_job(self, job: JobRecord) -> JobRecord:
        now = utcnow()
        job.created_at = job.created_at or now
        job.updated_at = now
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, provider, model, prompt, status, params_json, remote_job_id,
                    polling_url, error_message, estimated_cost, estimated_known, actual_cost,
                    output_path, created_at, updated_at, completed_at, parent_job_id,
                    extra_json, poll_count, kind
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.id,
                    job.provider,
                    job.model,
                    job.prompt,
                    job.status,
                    job.params_json,
                    job.remote_job_id,
                    job.polling_url,
                    job.error_message,
                    job.estimated_cost,
                    int(job.estimated_known),
                    job.actual_cost,
                    job.output_path,
                    job.created_at,
                    job.updated_at,
                    job.completed_at,
                    job.parent_job_id,
                    job.extra_json,
                    job.poll_count,
                    job.kind or "video",
                ),
            )
        return job

    def get_job(self, job_id: str) -> JobRecord | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row else None

    def list_jobs(self, *, status: str | None = None, limit: int = 200) -> list[JobRecord]:
        sql = "SELECT * FROM jobs"
        args: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            args.append(status)
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [_row_to_job(row) for row in rows]

    def active_jobs(self) -> list[JobRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE status IN ('queued','pending','in_progress') ORDER BY created_at ASC"
            ).fetchall()
        return [_row_to_job(row) for row in rows]

    def claim_job(self, job_id: str) -> JobRecord | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if not row or row["status"] != "queued":
                return None
            now = utcnow()
            conn.execute(
                "UPDATE jobs SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
                ("in_progress", now, job_id, "queued"),
            )
        return self.get_job(job_id)

    def update_job(self, job_id: str, **fields: Any) -> JobRecord | None:
        if not fields:
            return self.get_job(job_id)
        fields = {k: v for k, v in fields.items() if k != "id"}
        fields["updated_at"] = utcnow()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = list(fields.values()) + [job_id]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", values)
        return self.get_job(job_id)

    def daily_spend_usd(self, day_iso: str | None = None) -> float:
        day = day_iso or utcnow()[:10]
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(actual_cost), 0) AS total
                FROM jobs
                WHERE actual_cost IS NOT NULL AND substr(created_at, 1, 10) = ?
                """,
                (day,),
            ).fetchone()
        return float(row["total"] if row else 0.0)

    def insert_asset(self, asset: AssetRecord) -> AssetRecord:
        now = utcnow()
        asset.created_at = asset.created_at or now
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO assets (
                    id, kind, path, title, prompt, model, provider, seed,
                    character_id, style_id, cost, created_at, tags_json, source,
                    job_id, extra_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    asset.id,
                    asset.kind,
                    asset.path,
                    asset.title,
                    asset.prompt,
                    asset.model,
                    asset.provider,
                    asset.seed,
                    asset.character_id,
                    asset.style_id,
                    asset.cost,
                    asset.created_at,
                    json.dumps(list(asset.tags), ensure_ascii=False),
                    asset.source,
                    asset.job_id,
                    json.dumps(asset.extra or {}, ensure_ascii=False),
                ),
            )
        return asset

    def get_asset(self, asset_id: str) -> AssetRecord | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
        return _row_to_asset(row) if row else None

    def list_assets(
        self,
        *,
        kind: str | None = None,
        tag: str | None = None,
        character_id: str | None = None,
        style_id: str | None = None,
        query: str | None = None,
        limit: int = 200,
    ) -> list[AssetRecord]:
        sql = "SELECT * FROM assets WHERE 1=1"
        args: list[Any] = []
        if kind:
            sql += " AND kind = ?"
            args.append(kind)
        if character_id:
            sql += " AND character_id = ?"
            args.append(character_id)
        if style_id:
            sql += " AND style_id = ?"
            args.append(style_id)
        if tag:
            sql += " AND tags_json LIKE ?"
            args.append(f'%"{tag}"%')
        if query:
            sql += " AND (prompt LIKE ? OR title LIKE ? OR model LIKE ? OR tags_json LIKE ?)"
            like = f"%{query}%"
            args.extend([like, like, like, like])
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [_row_to_asset(row) for row in rows]

    def update_asset(self, asset_id: str, **fields: Any) -> AssetRecord | None:
        if "tags" in fields:
            fields["tags_json"] = json.dumps(list(fields.pop("tags") or []), ensure_ascii=False)
        if "extra" in fields:
            fields["extra_json"] = json.dumps(fields.pop("extra") or {}, ensure_ascii=False)
        fields = {k: v for k, v in fields.items() if k != "id"}
        if not fields:
            return self.get_asset(asset_id)
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = list(fields.values()) + [asset_id]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE assets SET {assignments} WHERE id = ?", values)
        return self.get_asset(asset_id)

    def delete_asset(self, asset_id: str) -> AssetRecord | None:
        asset = self.get_asset(asset_id)
        if not asset:
            return None
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM assets WHERE id = ?", (asset_id,))
        return asset


def _row_to_job(row: sqlite3.Row) -> JobRecord:
    data = dict(row)
    return JobRecord(
        id=data["id"],
        provider=data["provider"],
        model=data["model"],
        prompt=data["prompt"],
        status=data["status"],
        params_json=data["params_json"],
        remote_job_id=data["remote_job_id"],
        polling_url=data["polling_url"],
        error_message=data["error_message"],
        estimated_cost=data["estimated_cost"],
        estimated_known=int(data["estimated_known"] or 0),
        actual_cost=data["actual_cost"],
        output_path=data["output_path"],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
        completed_at=data["completed_at"],
        parent_job_id=data["parent_job_id"],
        extra_json=data["extra_json"] or "{}",
        poll_count=int(data["poll_count"] or 0),
        kind=data.get("kind") or "video",
    )


def _row_to_asset(row: sqlite3.Row) -> AssetRecord:
    data = dict(row)
    tags = load_json(data.get("tags_json"), [])
    extra = load_json(data.get("extra_json"), {})
    return AssetRecord(
        id=data["id"],
        kind=data["kind"],
        path=data["path"],
        title=data.get("title") or "",
        prompt=data.get("prompt") or "",
        model=data.get("model") or "",
        provider=data.get("provider") or "",
        seed=data.get("seed"),
        character_id=data.get("character_id"),
        style_id=data.get("style_id"),
        cost=data.get("cost"),
        created_at=data.get("created_at") or "",
        tags=tags if isinstance(tags, list) else [],
        source=data.get("source") or "generated",
        job_id=data.get("job_id"),
        extra=extra if isinstance(extra, dict) else {},
    )


def dump_params(params: dict[str, Any]) -> str:
    return json.dumps(params, ensure_ascii=False)


def load_json(text: str | None, default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return default


def iter_as_dicts(jobs: Iterable[JobRecord]) -> list[dict[str, Any]]:
    return [job.to_public_dict() for job in jobs]
