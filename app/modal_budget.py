"""Monthly spending limit for the own Modal GPUs, shared by MeloForge and Atelier.

Modal bills GPU seconds: model loading, generation, and the idle time before a scale-to-zero
container shuts down (scaledown_window). The ledger records, per server, when each job used the
GPU; the month's cost is the union of [start, end + idle] intervals times the GPU price, so jobs
that share one warm container are not counted twice. Spending from elsewhere (another computer,
manual tests) can be entered as the amount the Modal dashboard shows.

Stdlib only. The same file lives in both apps; the ledger file is shared between them:
%LOCALAPPDATA%\\Modal Budget\\ledger.json (override with MODAL_BUDGET_LEDGER).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_LIMIT_USD = 30.0  # Modal's free monthly credit

# server -> (USD per GPU hour, idle seconds before scale-down). acestep-15 may fall back to an
# A100-80GB, so it is priced at that (higher) rate.
SERVERS = {
    "acestep-15": (2.50, 300),
    "ltx-video": (1.95, 180),
    "bggpt27b": (1.95, 300),
    "lipsync": (1.95, 180),  # InfiniteTalk on an L40S
}
OTHER = (1.95, 300)


class BudgetExceeded(Exception):
    def __init__(self, projected: float, limit: float, spent: float):
        self.projected, self.limit, self.spent = projected, limit, spent
        super().__init__(
            f"Месечният лимит за Modal е ${limit:.2f}; изразходвани ~${spent:.2f}, "
            f"тази задача би го докарала до ~${projected:.2f}. Задачата не е изпратена."
        )


def limit_usd() -> float:
    try:
        return float(os.environ.get("MODAL_MONTHLY_BUDGET_USD") or DEFAULT_LIMIT_USD)
    except ValueError:
        return DEFAULT_LIMIT_USD


def server_for(url: str) -> str | None:
    """Which Modal server an endpoint address belongs to; None when it is not on Modal."""
    host = (urlparse(url or "").hostname or "").lower()
    if not host.endswith((".modal.run", ".modal.direct")):
        return None
    for name in SERVERS:
        if name in host:
            return name
    return host.split(".")[0]


def _ledger_path() -> Path:
    custom = os.environ.get("MODAL_BUDGET_LEDGER")
    if custom:
        return Path(custom)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "Modal Budget" / "ledger.json"


def _month(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).strftime("%Y-%m")  # noqa: UP017 - same file in Atelier (Python 3.10)


class _Lock:
    """Cross-process lock: both apps may write the ledger at the same time."""

    def __init__(self, path: Path):
        self.path = path.with_suffix(".lock")

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(200):
            try:
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > 30:
                        self.path.unlink(missing_ok=True)  # left over from a crashed process
                except OSError:
                    pass
                time.sleep(0.05)
        raise TimeoutError("Modal budget ledger is locked")

    def __exit__(self, *_exc):
        os.close(self.fd)
        self.path.unlink(missing_ok=True)


def _read(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def _write(path: Path, entries: list[dict]) -> None:
    month = _month()
    keep = [e for e in entries if e.get("month", month) >= _month(time.time() - 62 * 86400)]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _cost(entries: list[dict], month: str, now: float) -> tuple[float, dict[str, float]]:
    by_server: dict[str, list[tuple[float, float, float]]] = {}
    offset = 0.0
    for e in entries:
        if e.get("month") != month:
            continue
        if e.get("kind") == "outside":
            offset = float(e.get("usd") or 0)  # the latest entered dashboard amount wins
            continue
        rate, idle = SERVERS.get(e["server"], OTHER)
        expected_end = e["start"] + float(e.get("expected_seconds") or 0)
        # A job still open counts until now; one open for hours was lost (app closed): its estimate.
        end = e.get("end") or (max(now, expected_end) if now - e["start"] < 7200 else expected_end)
        by_server.setdefault(e["server"], []).append((e["start"], end + idle, rate))
    totals: dict[str, float] = {}
    for server, spans in by_server.items():
        spans.sort()
        usd, cur_start, cur_end, cur_rate = 0.0, *spans[0]
        for start, end, rate in spans[1:]:
            if start <= cur_end:
                cur_end, cur_rate = max(cur_end, end), max(cur_rate, rate)
            else:
                usd += (cur_end - cur_start) / 3600 * cur_rate
                cur_start, cur_end, cur_rate = start, end, rate
        usd += (cur_end - cur_start) / 3600 * cur_rate
        totals[server] = round(usd, 4)
    return round(sum(totals.values()) + offset, 4), {**totals, **({"outside": offset} if offset else {})}


def status() -> dict:
    now = time.time()
    entries = _read(_ledger_path())
    spent, by_server = _cost(entries, _month(now), now)
    limit = limit_usd()
    return {"month": _month(now), "limit_usd": limit, "spent_usd": spent, "remaining_usd": round(max(0.0, limit - spent), 4),
            "by_server": by_server, "estimate_note": "Оценка по GPU времето на този компютър плюс въведеното от таблото на Modal."}


def job_cost(server: str, expected_seconds: float) -> float:
    rate, idle = SERVERS.get(server, OTHER)
    return round((expected_seconds + idle) / 3600 * rate, 4)


def start(server: str, expected_seconds: float, *, app: str, ref: str = "") -> str:
    """Check the monthly limit and record a job about to use the GPU. Raises BudgetExceeded."""
    path = _ledger_path()
    now = time.time()
    with _Lock(path):
        entries = _read(path)
        spent, _ = _cost(entries, _month(now), now)
        projected = round(spent + job_cost(server, expected_seconds), 4)
        if projected > limit_usd():
            raise BudgetExceeded(projected, limit_usd(), spent)
        entry_id = uuid.uuid4().hex
        entries.append({"id": entry_id, "kind": "job", "app": app, "server": server, "ref": ref, "month": _month(now),
                        "start": now, "end": None, "expected_seconds": expected_seconds})
        _write(path, entries)
    return entry_id


def finish(entry_id: str | None) -> None:
    """The job no longer uses the GPU (done, failed or given up)."""
    if not entry_id:
        return
    path = _ledger_path()
    with _Lock(path):
        entries = _read(path)
        for e in entries:
            if e.get("id") == entry_id and not e.get("end"):
                e["end"] = time.time()
        _write(path, entries)


def set_outside_spend(usd: float) -> dict:
    """Spending this month not seen by this computer, e.g. the amount on the Modal dashboard
    minus what this ledger already counts, or simply tests run from elsewhere."""
    path = _ledger_path()
    with _Lock(path):
        entries = [e for e in _read(path) if not (e.get("kind") == "outside" and e.get("month") == _month())]
        entries.append({"id": uuid.uuid4().hex, "kind": "outside", "usd": max(0.0, float(usd)), "month": _month()})
        _write(path, entries)
    return status()
