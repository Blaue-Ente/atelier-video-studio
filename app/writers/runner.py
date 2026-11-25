"""One background writing task per series, with progress saved in series.json.

A run also keeps `run.json` in the series folder: which runner owns it and when it last
beat. The server and the CLI are separate processes over the same files, so a run with a
fresh heartbeat from another owner is still running, not interrupted.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
import time
import uuid
from typing import Any

from app.errors import AtelierError, ValidationFailed
from app.writers.engine import WritersRoom
from app.writers.store import SeriesStore

log = logging.getLogger(__name__)

STAGES = {"references", "bible", "outline", "pilot", "episodes", "all"}
HEARTBEAT_SECONDS = 15.0
STALE_SECONDS = 90.0
_BUSY = "За тази серия вече се пише. Изчакай да свърши."
_BUSY_ELSEWHERE = "За тази серия се пише в друг процес (CLI или друг сървър). Изчакай да свърши."


def _process_alive(pid: int) -> bool:
    """Whether a process with this pid still runs. Unknown counts as alive (the heartbeat decides)."""
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it exists; anything else: it is gone
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)  # POSIX only: signal 0 checks existence (on Windows os.kill would terminate)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


class SeriesRunner:
    def __init__(self, store: SeriesStore, room: WritersRoom) -> None:
        self.store = store
        self.room = room
        self.owner = uuid.uuid4().hex
        self.clock = time.time
        self._tasks: dict[str, asyncio.Task] = {}

    # --- ownership ---

    def _lock_path(self, slug: str):
        return self.store.folder(slug) / "run.json"

    def _read_lock(self, slug: str) -> dict[str, Any] | None:
        path = self._lock_path(slug)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _beat(self, slug: str) -> None:
        path = self._lock_path(slug)
        try:
            path.write_text(
                json.dumps({"owner": self.owner, "pid": os.getpid(), "heartbeat_at": self.clock()}), encoding="utf-8"
            )
        except OSError as exc:  # a missed beat only matters after STALE_SECONDS
            log.debug("heartbeat for %s failed: %s", slug, exc)

    def _release(self, slug: str) -> None:
        lock = self._read_lock(slug)
        if lock and lock.get("owner") == self.owner:
            with contextlib.suppress(OSError):
                self._lock_path(slug).unlink()

    def running_elsewhere(self, slug: str) -> bool:
        lock = self._read_lock(slug)
        if not lock or lock.get("owner") == self.owner:
            return False
        try:
            age = self.clock() - float(lock.get("heartbeat_at") or 0)
        except (TypeError, ValueError):
            return False
        if age >= STALE_SECONDS:
            return False
        pid = lock.get("pid")
        return not isinstance(pid, int) or _process_alive(pid)

    def is_running(self, slug: str) -> bool:
        task = self._tasks.get(slug)
        return task is not None and not task.done()

    def is_busy(self, slug: str) -> bool:
        return self.is_running(slug) or self.running_elsewhere(slug)

    def _check_free(self, slug: str) -> None:
        if self.is_running(slug):
            raise AtelierError(_BUSY, code="busy", status_code=409)
        if self.running_elsewhere(slug):
            raise AtelierError(_BUSY_ELSEWHERE, code="busy", status_code=409)

    # --- status ---

    def status(self, slug: str) -> dict[str, Any]:
        """The saved progress. A run whose owner stopped beating shows as interrupted."""
        series = self.store.load(slug)
        if series.progress.get("state") == "running" and not self.is_busy(slug):
            series.progress = {**series.progress, "state": "interrupted", "message": "Прекъснато. Натисни „Продължи“."}
            self.store.save(series)
        return dict(series.progress)

    def list(self) -> list[dict[str, Any]]:
        items = self.store.list()
        for item in items:
            if (item.get("progress") or {}).get("state") == "running":
                item["progress"] = self.status(item["slug"])
        return items

    def _set(self, slug: str, **fields: Any) -> dict[str, Any]:
        series = self.store.load(slug)
        series.progress = {**series.progress, **fields}
        self.store.save(series)
        return dict(series.progress)

    # --- starting ---

    def _prepare(
        self, slug: str, stage: str, numbers: list[int] | None, regenerate: bool, started_at: float | None
    ) -> dict[str, Any]:
        self.store.load(slug)
        if stage not in STAGES:
            raise ValidationFailed(f"Непознат етап „{stage}“.")
        self._check_free(slug)
        self._beat(slug)
        request = {
            "stage": stage,
            "episodes": [int(n) for n in numbers or []],
            "regenerate": bool(regenerate),
            "started_at": started_at if started_at is not None else self.clock(),
        }
        return self._set(slug, state="running", stage=stage, done=0, total=0, message="Започвам", request=request)

    def start(
        self,
        slug: str,
        stage: str,
        numbers: list[int] | None = None,
        regenerate: bool = False,
        *,
        started_at: float | None = None,
    ) -> dict[str, Any]:
        progress = self._prepare(slug, stage, numbers, regenerate, started_at)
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
        *,
        started_at: float | None = None,
    ) -> dict[str, Any]:
        """Run in the caller's loop (CLI). Progress is saved like a background run; returns the final state."""
        self._prepare(slug, stage, numbers, regenerate, started_at)
        await self._run(slug, stage, numbers, regenerate, echo=echo)
        return dict(self.store.load(slug).progress)

    def _resume_plan(self, slug: str) -> tuple[str, list[int] | None, bool, float | None] | None:
        """The stopped run's request, minus episodes it already rewrote. None: nothing is left to do."""
        progress = self.store.load(slug).progress
        request = progress.get("request") or {}
        stage = request.get("stage") or progress.get("stage") or "all"
        if stage not in STAGES:
            stage = "all"
        numbers = [int(n) for n in request.get("episodes") or []] or None
        regenerate = bool(request.get("regenerate"))
        started_at = request.get("started_at")
        if regenerate and stage in {"episodes", "all"} and started_at is not None:
            # Episodes written after the run started are its own work; do not pay for them twice.
            outline = self.store.read_outline(slug)
            wanted = numbers or ([e.number for e in outline.episodes] if outline else [])
            left = []
            for number in wanted:
                found = self.store.read_episode(slug, number)
                if found is None or float(found[1].get("written_at") or 0) < float(started_at):
                    left.append(number)
            if not left:
                return None
            numbers = left
        return stage, numbers, regenerate, started_at

    def resume(self, slug: str) -> dict[str, Any]:
        plan = self._resume_plan(slug)
        if plan is None:
            self._check_free(slug)
            return self._set(slug, state="done", message="Готово")
        stage, numbers, regenerate, started_at = plan
        return self.start(slug, stage, numbers, regenerate, started_at=started_at)

    async def resume_now(self, slug: str, echo=None) -> dict[str, Any]:
        plan = self._resume_plan(slug)
        if plan is None:
            self._check_free(slug)
            return self._set(slug, state="done", message="Готово")
        stage, numbers, regenerate, started_at = plan
        return await self.run_now(slug, stage, numbers, regenerate, echo=echo, started_at=started_at)

    # --- the run ---

    async def _heartbeat(self, slug: str) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            self._beat(slug)

    async def _run(
        self, slug: str, stage: str, numbers: list[int] | None, regenerate: bool, echo=None
    ) -> None:
        def report(name: str, done: int, total: int, message: str) -> None:
            self._beat(slug)
            self._set(slug, state="running", stage=name, done=done, total=total, message=message)
            if echo:
                echo(name, done, total, message)

        beating = asyncio.get_running_loop().create_task(self._heartbeat(slug))
        try:
            await self.room.run(slug, stage, numbers, regenerate=regenerate, progress=report)
        except Exception as exc:  # the UI shows the message; finished steps stay on disk
            message = exc.message if isinstance(exc, AtelierError) else str(exc) or type(exc).__name__
            log.warning("series %s stage %s failed: %s", slug, stage, message)
            self._set(slug, state="error", message=message)
            return
        else:
            self._set(slug, state="done", message="Готово")
        finally:
            beating.cancel()
            self._release(slug)
            if self._tasks.get(slug) is asyncio.current_task():
                self._tasks.pop(slug, None)

    async def wait(self, slug: str) -> None:
        task = self._tasks.get(slug)
        if task is not None:
            await task
