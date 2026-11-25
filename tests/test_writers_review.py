"""Fixes from the independent review of the writers room (resume, run ownership, series settings, context)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.errors import AtelierError
from tests.test_writers import FakeWriterLLM, _new_series


@pytest.fixture
def mrt(montage_runtime):
    fake = FakeWriterLLM()
    montage_runtime.montage.llm.chat_fn = fake
    montage_runtime.writers.fake = fake
    return montage_runtime


def _block_on(mrt, stage: str, *, after: int = 0):
    """Make the fake model hang at `stage` (after `after` calls of it) until the returned event is set."""
    fake = mrt.writers.fake
    gate = asyncio.Event()
    reached = asyncio.Event()
    seen = {"n": 0}

    async def chat(*, system, user, model, images=None):
        if system.startswith(f"[stage:{stage}]"):
            seen["n"] += 1
            if seen["n"] > after and not gate.is_set():
                reached.set()
                await gate.wait()
        return await fake(system=system, user=user, model=model, images=images)

    mrt.montage.llm.chat_fn = chat
    return gate, reached


def _other_process(mrt):
    """A second runner on the same files, as a CLI or a second server would have."""
    from app.writers.runner import SeriesRunner

    return SeriesRunner(mrt.series, mrt.writers)


async def _die(runner, slug):
    """The process running this series goes away mid-run."""
    task = runner._tasks[slug]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ---------- Important 1: resume continues the run that stopped ----------


async def test_resume_finishes_an_all_run_cut_at_the_pilot(mrt):
    slug = _new_series(mrt.writers, episode_count=2)
    first = _other_process(mrt)
    _gate, reached = _block_on(mrt, "pilot")
    first.start(slug, "all")
    await asyncio.wait_for(reached.wait(), 5)
    await _die(first, slug)

    mrt.montage.llm.chat_fn = mrt.writers.fake
    runner = mrt.series_runner
    assert runner.status(slug)["state"] == "interrupted"
    runner.resume(slug)
    await runner.wait(slug)
    assert runner.status(slug)["state"] == "done"
    assert mrt.series.read_pilot(slug)
    assert mrt.series.episode_numbers(slug) == [1, 2]


async def test_resume_regenerates_only_the_requested_episode(mrt):
    slug = _new_series(mrt.writers, episode_count=3)
    await mrt.writers.run(slug, "all")
    mrt.writers.fake.version = 2
    first = _other_process(mrt)
    _gate, reached = _block_on(mrt, "scene")
    first.start(slug, "episodes", [1], regenerate=True)
    await asyncio.wait_for(reached.wait(), 5)
    await _die(first, slug)

    mrt.montage.llm.chat_fn = mrt.writers.fake
    mrt.writers.fake.calls.clear()
    mrt.series_runner.resume(slug)
    await mrt.series_runner.wait(slug)
    assert "Version 2" in mrt.series.read_episode(slug, 1)[0]
    assert "Version 1" in mrt.series.read_episode(slug, 2)[0]
    assert "Version 1" in mrt.series.read_episode(slug, 3)[0]
    written = {u.split("\n")[0] for stage, u in mrt.writers.fake.calls if stage == "summary"}
    assert written == {"Episode 1: Episode 1 title"}


async def test_resume_over_http(mrt, montage_client):
    slug = _new_series(mrt.writers, episode_count=1)
    first = _other_process(mrt)
    _gate, reached = _block_on(mrt, "outline")
    first.start(slug, "all")
    await asyncio.wait_for(reached.wait(), 5)
    await _die(first, slug)
    mrt.montage.llm.chat_fn = mrt.writers.fake

    res = montage_client.post(f"/api/series/{slug}/generate", json={"resume": True})
    assert res.status_code == 200, res.text
    await mrt.series_runner.wait(slug)
    assert mrt.series.episode_numbers(slug) == [1]


# ---------- Important 3: a run in another process is not "interrupted" ----------


async def test_run_in_another_process_stays_running_and_blocks(mrt, montage_client):
    slug = _new_series(mrt.writers, episode_count=1)
    other = _other_process(mrt)
    gate, reached = _block_on(mrt, "bible")
    other.start(slug, "all")
    await asyncio.wait_for(reached.wait(), 5)

    runner = mrt.series_runner
    assert runner.status(slug)["state"] == "running"
    with pytest.raises(AtelierError) as info:
        runner.start(slug, "all")
    assert info.value.status_code == 409
    with pytest.raises(AtelierError):
        await runner.run_now(slug, "all")
    assert montage_client.delete(f"/api/series/{slug}").status_code == 409
    listed = {s["slug"]: s for s in montage_client.get("/api/series").json()["series"]}
    assert listed[slug]["progress"]["state"] == "running"

    gate.set()
    await other.wait(slug)
    assert runner.status(slug)["state"] == "done"


async def test_stale_run_of_a_dead_process_becomes_interrupted(mrt, montage_client):
    slug = _new_series(mrt.writers, episode_count=1)
    other = _other_process(mrt)
    gate, reached = _block_on(mrt, "bible")
    other.start(slug, "all")
    await asyncio.wait_for(reached.wait(), 5)

    runner = mrt.series_runner
    real_clock = runner.clock
    runner.clock = lambda: real_clock() + 600  # its heartbeat is ten minutes old
    listed = {s["slug"]: s for s in montage_client.get("/api/series").json()["series"]}
    assert listed[slug]["progress"]["state"] == "interrupted"
    assert runner.status(slug)["state"] == "interrupted"
    gate.set()
    await other.wait(slug)


def test_lock_of_a_process_that_exited_is_stale_at_once(mrt):
    """A server stopped mid-run leaves a fresh heartbeat; its pid is gone, so resume is offered right away."""
    import subprocess
    import sys
    import time

    slug = _new_series(mrt.writers, episode_count=1)
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    series = mrt.series.load(slug)
    series.progress = {"state": "running", "stage": "bible", "request": {"stage": "all"}}
    mrt.series.save(series)
    (mrt.series.folder(slug) / "run.json").write_text(
        json.dumps({"owner": "gone", "pid": proc.pid, "heartbeat_at": time.time()}), encoding="utf-8"
    )
    assert mrt.series_runner.status(slug)["state"] == "interrupted"


# ---------- Important 4: the model of an existing series can be changed ----------


def test_cli_series_set_changes_model_language_and_clears_notes(mrt, monkeypatch, capsys):
    import app.cli as cli

    monkeypatch.setattr(cli, "build_runtime", lambda *a, **k: mrt)
    slug = _new_series(mrt.writers)
    series = mrt.series.load(slug)
    series.feedback = ["old note"]
    mrt.series.save(series)

    code = cli.main(["series", "set", slug, "--model", "ollama:gemma4:12b", "--language", "Bulgarian",
                     "--clear-notes"])
    assert code == 0, capsys.readouterr().err
    series = mrt.series.load(slug)
    assert series.writer_model == "ollama:gemma4:12b"
    assert series.language == "Bulgarian"
    assert series.feedback == []
    assert "ollama:gemma4:12b" in capsys.readouterr().out


async def test_scene_written_as_plain_prose_is_accepted(mrt):
    """Some models answer a scene with the narration itself instead of {"text": ...}; the prose is the scene."""
    fake = mrt.writers.fake

    async def chat(*, system, user, model, images=None):
        if system.startswith("[stage:scene]"):
            words = int(__import__("re").search(r"Words: (\d+)", user).group(1))
            return "At 3:01 a.m. the radio crackles.\n\n" + " ".join(["word"] * (words - 6))
        return await fake(system=system, user=user, model=model, images=images)

    mrt.montage.llm.chat_fn = chat
    slug = _new_series(mrt.writers, episode_count=1)
    await mrt.writers.run(slug, "all")
    script = mrt.series.read_episode(slug, 1)[0]
    assert "At 3:01 a.m. the radio crackles." in script and "{" not in script


async def test_plain_text_is_not_accepted_where_structure_is_needed(mrt):
    from app.errors import ValidationFailed

    fake = mrt.writers.fake

    async def chat(*, system, user, model, images=None):
        if system.startswith("[stage:outline]"):
            return "Episode one: the call. Episode two: the reef."
        return await fake(system=system, user=user, model=model, images=images)

    mrt.montage.llm.chat_fn = chat
    slug = _new_series(mrt.writers, episode_count=2)
    with pytest.raises(ValidationFailed):
        await mrt.writers.run(slug, "all")


# ---------- Important 5: local models get enough context ----------


class _NoSecrets:
    def get(self, _provider):  # pragma: no cover
        raise AssertionError("no key for ollama")


def _capture(seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": '{"text": "ok"}'}})

    return httpx.MockTransport(handler)


async def test_ollama_context_fits_the_prompt(monkeypatch):
    from app.llm import JsonLLM
    from app.writers.models import SceneText

    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    seen: list[dict] = []
    llm = JsonLLM(_NoSecrets(), transport=_capture(seen))
    await llm.complete(model="ollama:gemma4:12b", system="s", user="short", schema=SceneText, retries=0)
    small = seen[-1]["options"]["num_ctx"]
    assert small >= 8192

    long_user = "word " * 15000  # about 75k characters: far past Ollama's default context
    await llm.complete(model="ollama:gemma4:12b", system="s", user=long_user, schema=SceneText, retries=0)
    big = seen[-1]["options"]["num_ctx"]
    assert big > small and big >= len(long_user) // 4 + 4096
    assert big <= 32768


async def test_pilot_prompt_gets_the_season_in_brief(mrt):
    slug = _new_series(mrt.writers, episode_count=3)
    await mrt.writers.run(slug, "bible")
    await mrt.writers.run(slug, "outline")
    await mrt.writers.generate_pilot(slug)
    user = next(u for stage, u in mrt.writers.fake.calls if stage == "pilot")
    assert "Episode 3 title" in user and "log 3" in user
    assert "Hook 3" not in user and '"beats"' not in user  # only titles and loglines, not the whole outline
