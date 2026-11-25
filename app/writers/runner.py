"""One background writing task per series, with progress saved in series.json."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.errors import AtelierError, ValidationFailed
from app.writers.engine import WritersRoom
from app.writers.store import SeriesStore

log = logging.getLogger(__name__)

STAGES = {"bible", "outline", "pilot", "episodes", "all"}


class SeriesRunner:
    def __init__(self, store: SeriesStore, room: WritersRoom) -> None:
        self.store = store
        self.room = room
        self._tasks: dict[str, asyncio.Task] = {}

    def is_running(self, slug: str) -> bool:
        task = self._tasks.get(slug)
        return task is not None and not task.done()

    def status(self, slug: str) -> dict[str, Any]:
        """The saved progress. A run that died with the server shows as interrupted."""
        series = self.store.load(slug)
        if series.progress.get("state") == "running" and not self.is_running(slug):
            series.progress = {**series.progress, "state": "interrupted", "message": "Прекъснато. Натисни „Продължи“."}
            self.store.save(series)
        return dict(series.progress)

    def _set(self, slug: str, **fields: Any) -> dict[str, Any]:
        series = self.store.load(slug)
        series.progress = {**series.progress, **fields}
        self.store.save(series)
        return dict(series.progress)

    def start(
        self,
        slug: str,
        stage: str,
        numbers: list[int] | None = None,
        regenerate: bool = False,
    ) -> dict[str, Any]:
        self.store.load(slug)
        if stage not in STAGES:
            raise ValidationFailed(f"Непознат етап „{stage}“.")
        if self.is_running(slug):
            raise AtelierError("За тази серия вече се пише. Изчакай да свърши.", code="busy", status_code=409)
        progress = self._set(slug, state="running", stage=stage, done=0, total=0, message="Започвам")
        loop = asyncio.get_running_loop()
        self._tasks[slug] = loop.create_task(self._run(slug, stage, numbers, regenerate))
        return progress

    async def run_now(
        self,
        slug: str,
        stage: str,
        numbers: list[int] | None = None,
        regenerate: bool = False,
        echo=None,
    ) -> dict[str, Any]:
        """Run in the caller's loop (CLI). Progress is saved like a background run; returns the final state."""
        self.store.load(slug)
        if stage not in STAGES:
            raise ValidationFailed(f"Непознат етап „{stage}“.")
        if self.is_running(slug):
            raise AtelierError("За тази серия вече се пише. Изчакай да свърши.", code="busy", status_code=409)
        self._set(slug, state="running", stage=stage, done=0, total=0, message="Започвам")
        await self._run(slug, stage, numbers, regenerate, echo=echo)
        return dict(self.store.load(slug).progress)

    async def _run(
        self, slug: str, stage: str, numbers: list[int] | None, regenerate: bool, echo=None
    ) -> None:
        def report(name: str, done: int, total: int, message: str) -> None:
            self._set(slug, state="running", stage=name, done=done, total=total, message=message)
            if echo:
                echo(name, done, total, message)

        try:
            await self.room.run(slug, stage, numbers, regenerate=regenerate, progress=report)
        except Exception as exc:  # the UI shows the message; finished steps stay on disk
            message = exc.message if isinstance(exc, AtelierError) else str(exc) or type(exc).__name__
            log.warning("series %s stage %s failed: %s", slug, stage, message)
            self._set(slug, state="error", message=message)
            return
        self._set(slug, state="done", message="Готово")

    async def wait(self, slug: str) -> None:
        task = self._tasks.get(slug)
        if task is not None:
            await task
