from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from app.schemas import JobRecord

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
    poll_count INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at);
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
                    extra_json, poll_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
