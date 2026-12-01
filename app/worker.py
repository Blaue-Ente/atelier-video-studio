from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from app.db import Database, utcnow
from app.errors import ProviderError
from app.gallery import Gallery
from app.providers.registry import ProviderRegistry
from app.schemas import ACTIVE_STATUSES, TERMINAL_STATUSES
from app.service import JobService
from app.settings_store import SettingsStore

LOCAL_JOB_KINDS = frozenset({"render", "narrate"})

log = logging.getLogger("atelier.worker")


class JobWorker:
    def __init__(
        self,
        db: Database,
        registry: ProviderRegistry,
        service: JobService,
        settings: SettingsStore,
        gallery: Gallery | None = None,
        montage=None,
    ) -> None:
        self.db = db
        self.registry = registry
        self.service = service
        self.settings = settings
        self.gallery = gallery
        self.montage = montage
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name="atelier-worker")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.tick()
            except Exception:
                log.exception("Worker tick failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                continue

    async def tick(self) -> None:
        for job in self.db.active_jobs():
            if self._stop.is_set():
                return
            await self._poll_one(job.id)

    async def wait_for(self, job_id: str, *, timeout: float | None = None) -> Any:
        timeout = timeout if timeout is not None else self.settings.current.job_timeout_seconds
        deadline = asyncio.get_event_loop().time() + timeout
        while True:
            job = self.db.get_job(job_id)
            if not job:
                raise ProviderError("Job disappeared.", kind="provider", status_code=404)
            if job.status in TERMINAL_STATUSES:
                return job
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                self.db.update_job(
                    job_id,
                    status="expired",
                    error_message="Timed out waiting for the provider.",
                    completed_at=utcnow(),
                )
                return self.db.get_job(job_id)
            await self._poll_one(job_id)
            job = self.db.get_job(job_id)
            if job and job.status in TERMINAL_STATUSES:
                return job
            interval = self._interval_for(job.poll_count if job else 0)
            await asyncio.sleep(min(interval, max(0.1, remaining)))

    def _interval_for(self, poll_count: int) -> float:
        settings = self.settings.current
        start = max(1.0, float(settings.poll_interval_seconds or 10))
        cap = max(start, float(settings.poll_max_interval_seconds or 30))
        return min(cap, start * (1.2 ** max(0, poll_count)))

    async def _poll_one(self, job_id: str) -> None:
        job = self.db.get_job(job_id)
        if not job or job.status not in ACTIVE_STATUSES:
            return
        if (job.kind or "video") in LOCAL_JOB_KINDS:
            await self._run_local(job)
            return
        if not job.remote_job_id:
            return
        if _job_timed_out(job.created_at, self.settings.current.job_timeout_seconds):
            self.db.update_job(
                job_id,
                status="expired",
                error_message="Job exceeded the local timeout while waiting on the provider.",
                completed_at=utcnow(),
            )
            _close_budget(job.extra_json)
            return
        provider = self.registry.get(job.provider)
        try:
            result = await provider.poll(remote_id=job.remote_job_id, polling_url=job.polling_url)
        except Exception as exc:
            log.warning("Poll failed for job %s: %s", job_id, exc)
            extra = json.loads(job.extra_json or "{}")
            extra["last_poll_error"] = str(exc)
            self.db.update_job(job_id, extra_json=json.dumps(extra), poll_count=job.poll_count + 1)
            return

        extra = json.loads(job.extra_json or "{}")
        extra["last_poll"] = {
            "status": result.status,
            "generation_id": result.generation_id,
            "has_urls": bool(result.unsigned_urls),
        }
        fields: dict[str, Any] = {
            "status": result.status,
            "poll_count": job.poll_count + 1,
            "extra_json": json.dumps(extra),
        }
        queue_limit = getattr(provider, "queue_timeout_seconds", None)
        if (
            queue_limit
            and result.status in ("pending", "queued")
            and _job_timed_out(job.created_at, float(queue_limit))
        ):
            fields["status"] = "failed"
            fields["completed_at"] = utcnow()
            fields["error_message"] = (
                f"No GPU slot was free for {round(float(queue_limit) / 60)} minutes; Atelier stopped waiting. "
                "The job may still be queued at the provider: cancel it in its dashboard if unwanted."
            )
        if result.error:
            fields["error_message"] = result.error
        if result.cost_usd is not None:
            fields["actual_cost"] = result.cost_usd
        if result.status == "completed":
            dest = self.service.output_path_for(job)
            try:
                saved = await provider.download(
                    remote_id=job.remote_job_id,
                    polling_url=job.polling_url,
                    dest=dest,
                    urls=result.unsigned_urls,
                )
                fields["output_path"] = str(saved)
                fields["completed_at"] = utcnow()
                if self.gallery:
                    try:
                        self.gallery.ingest_job_output(job, str(saved), cost=result.cost_usd)
                    except Exception:
                        log.warning("Could not copy completed job %s into the gallery", job_id, exc_info=True)
            except Exception as exc:
                # The file can lag a few seconds behind "completed" (e.g. a Modal volume):
                # keep the job active and try again on the next polls before giving up.
                attempts = int(extra.get("download_attempts") or 0) + 1
                extra["download_attempts"] = attempts
                fields["extra_json"] = json.dumps(extra)
                if attempts < DOWNLOAD_ATTEMPTS:
                    fields["status"] = "in_progress"
                    log.warning("Download for job %s failed (attempt %s), retrying: %s", job_id, attempts, exc)
                else:
                    fields["status"] = "failed"
                    fields["error_message"] = f"Video generated but download failed: {exc}"
                    fields["completed_at"] = utcnow()
        elif result.status in TERMINAL_STATUSES:
            fields["completed_at"] = utcnow()
        self.db.update_job(job_id, **fields)
        if fields.get("status") in TERMINAL_STATUSES:
            _close_budget(fields.get("extra_json") or job.extra_json)


    async def _run_local(self, job) -> None:
        if not self.montage:
            return
        if job.status != "queued":
            return
        claimed = self.db.claim_job(job.id)
        if not claimed:
            return
        await asyncio.to_thread(self.montage.process_job, claimed)


DOWNLOAD_ATTEMPTS = 6


def _close_budget(extra_json: str | None) -> None:
    """A job on a Modal GPU stopped using it: close its entry in the shared monthly ledger."""
    try:
        entry = json.loads(extra_json or "{}").get("modal_budget_entry")
    except ValueError:
        return
    if entry:
        from app import modal_budget

        try:
            modal_budget.finish(entry)
        except (OSError, TimeoutError):
            log.warning("Modal budget ledger could not be updated")


def _job_timed_out(created_at: str, timeout_seconds: float) -> bool:
    from datetime import datetime, timezone

    if not created_at:
        return False
    try:
        stamp = created_at.replace("Z", "+00:00")
        started = datetime.fromisoformat(stamp)
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - started).total_seconds()
        return age > timeout_seconds
    except ValueError:
        return False
