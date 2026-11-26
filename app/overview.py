"""One look at the studio: money spent today, what waits for the user, and where to continue."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.db import utcnow


def _recent(iso: str | None, hours: float = 36) -> bool:
    try:
        when = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - when < timedelta(hours=hours)


def spend(rt: Any) -> dict[str, Any]:
    day = utcnow()[:10]
    by_provider: dict[str, float] = {}
    with rt.db._lock, rt.db._connect() as conn:  # noqa: SLF001 - a read-only aggregate next to daily_spend_usd
        rows = conn.execute(
            "SELECT provider, COALESCE(SUM(actual_cost), 0) AS total FROM jobs "
            "WHERE actual_cost IS NOT NULL AND substr(created_at, 1, 10) = ? GROUP BY provider", (day,)).fetchall()
    for row in rows:
        if float(row["total"] or 0) > 0:
            by_provider[str(row["provider"])] = round(float(row["total"]), 4)
    pending = 0.0
    for clip in rt.musicvideo.list():
        if clip.get("status") == "needs_confirm":
            pending += float((clip.get("estimate") or {}).get("amount_usd") or 0)
    settings = rt.settings.current
    return {"today_usd": round(sum(by_provider.values()), 4), "by_provider": by_provider,
            "pending_usd": round(pending, 4), "daily_cap_usd": settings.daily_spend_cap_usd,
            "per_job_cap_usd": settings.per_job_spend_cap_usd}


def inbox(rt: Any) -> list[dict[str, Any]]:
    """Everything that cannot go on without the user, newest first, each with the one action that unblocks it."""
    items: list[dict[str, Any]] = []
    for clip in rt.musicvideo.list():
        name, title, status = clip["project"], clip.get("title") or clip["project"], clip.get("status")
        est = clip.get("estimate") or {}
        if status == "needs_confirm":
            fits = est.get("fits_budget") is not False
            items.append({"kind": "clip_confirm", "title": f"Клип „{title}“",
                          "detail": f"Оценка ${float(est.get('amount_usd') or 0):.2f}"
                                    + (f" при бюджет ${float(est['budget_usd']):.2f}" if est.get("budget_usd") is not None else "")
                                    + ("" if fits else ", не се побира в бюджета"),
                          "action": "Направи клипа" if fits else "Отвори", "target": {"tab": "clip", "clip": name},
                          "confirm": fits, "updated_at": clip.get("updated_at")})
        elif status in {"failed", "interrupted"}:
            items.append({"kind": "clip_failed", "title": f"Клип „{title}“ спря",
                          "detail": (clip.get("error") or "Прекъснат преди края.")[:160], "action": "Продължи",
                          "target": {"tab": "clip", "clip": name}, "updated_at": clip.get("updated_at")})
        elif status == "done":
            try:
                shots = rt.musicvideo.load(name).get("shots") or []
            except Exception:
                shots = []
            refused = [s for s in shots if s.get("error")]
            if refused and _recent(clip.get("updated_at")):
                items.append({"kind": "clip_shots", "title": f"{len(refused)} кадъра в „{title}“ имат проблем",
                              "detail": refused[0]["error"][:140], "action": "Прегледай",
                              "target": {"tab": "clip", "clip": name, "shot": refused[0]["id"]},
                              "updated_at": clip.get("updated_at")})
    for series in rt.series.list():
        if (series.get("pilot") or {}).get("status") == "pending":
            items.append({"kind": "pilot", "title": f"Пилот „{series['title']}“", "detail": "Пробата на стила чака одобрение.",
                          "action": "Прегледай", "target": {"tab": "series", "series": series["slug"]},
                          "updated_at": series.get("updated_at")})
    for job in rt.db.list_jobs(limit=60):
        if job.status == "failed" and _recent(job.completed_at or job.created_at, 24) and (job.kind or "video") not in {"image"}:
            items.append({"kind": "job_failed", "title": f"Задача {job.kind or 'video'} не мина",
                          "detail": (job.error_message or "")[:140], "action": "Опашка", "target": {"tab": "queue"},
                          "updated_at": job.completed_at or job.created_at})
    items.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return items


def resume(rt: Any) -> dict[str, Any] | None:
    """The most recently touched unfinished work."""
    candidates: list[dict[str, Any]] = []
    for clip in rt.musicvideo.list():
        label = {"needs_confirm": "чака потвърждение", "running": "работи", "failed": "спря",
                 "interrupted": "прекъснат", "done": "готов"}.get(clip.get("status"), clip.get("status"))
        candidates.append({"kind": "clip", "title": clip.get("title"), "state": label,
                           "target": {"tab": "clip", "clip": clip["project"]}, "updated_at": clip.get("updated_at"),
                           "unfinished": clip.get("status") != "done"})
    for series in rt.series.list():
        progress = series.get("progress") or {}
        candidates.append({"kind": "series", "title": series["title"],
                           "state": progress.get("stage") or progress.get("state") or "", "target": {"tab": "series",
                                                                                                      "series": series["slug"]},
                           "updated_at": series.get("updated_at"), "unfinished": True})
    for project in rt.montage.list_projects():
        candidates.append({"kind": "montage", "title": project.get("name"), "state": "",
                           "target": {"tab": "montage", "project": project.get("name")},
                           "updated_at": project.get("updated_at"), "unfinished": True})
    candidates.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    unfinished = [c for c in candidates if c["unfinished"]]
    return (unfinished or candidates or [None])[0]


def overview(rt: Any) -> dict[str, Any]:
    clips = rt.musicvideo.list()
    return {
        "spend": spend(rt),
        "inbox": inbox(rt),
        "resume": resume(rt),
        "counts": {"series": len(rt.series.list()), "clips": len(clips), "projects": len(rt.montage.list_projects())},
    }
