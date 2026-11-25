"""Writers room: formats, series store, prompts, engine, runner and export."""

from __future__ import annotations

import pytest

from app.errors import AtelierError

BUILTIN_FORMATS = {
    "horror-narration",
    "true-story",
    "micro-series",
    "sitcom-shorts",
    "explainer",
    "history-pov",
    "sleep-story",
}


# ---------- Task 1: writing formats ----------


def test_builtin_formats_load(runtime):
    from app.writers.formats import get_format, list_formats

    ids = {f.id for f in list_formats(runtime.paths)}
    assert BUILTIN_FORMATS <= ids
    assert get_format(runtime.paths, "sitcom-shorts").default_mode == "episodic"
    assert get_format(runtime.paths, "horror-narration").default_mode == "serial"
    sleep = get_format(runtime.paths, "sleep-story")
    assert sleep.minutes["min"] == 20 and sleep.minutes["max"] == 60


def test_user_format_overrides_builtin(runtime):
    from app.writers.formats import get_format, list_formats

    folder = runtime.paths.data_dir / "writing_formats"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "explainer.yaml").write_text(
        "id: explainer\nname: Mine\ndescription: my own\ndefault_mode: episodic\n"
        "minutes: {min: 1, max: 3, default: 2}\n",
        encoding="utf-8",
    )
    assert get_format(runtime.paths, "explainer").name == "Mine"
    assert sum(1 for f in list_formats(runtime.paths) if f.id == "explainer") == 1


def test_unknown_format_404(runtime):
    from app.writers.formats import get_format

    with pytest.raises(AtelierError) as info:
        get_format(runtime.paths, "no-such-format")
    assert info.value.status_code == 404


# ---------- Task 2: series store ----------


def test_slug_transliterates_cyrillic():
    from app.writers.store import series_slug

    assert series_slug("Мо и Пип", set()) == "mo-i-pip"
    assert series_slug("Мо и Пип", {"mo-i-pip"}) == "mo-i-pip-2"
    assert series_slug("Щъркел Юли", set()) == "shtarkel-yuli"
    assert series_slug("!!!", set()) == "series-1"
    assert len(series_slug("a" * 200, set())) <= 60


def test_create_and_reload_series(runtime):
    from app.writers.store import SeriesStore

    store = SeriesStore(runtime.paths)
    created = store.create(
        {"title": "After the Shutdown", "idea": "power goes out forever", "mode": "serial",
         "format_id": "horror-narration", "episode_count": 40, "episode_minutes": 12},
        default_model="x-ai/grok-4-fast",
    )
    assert created.slug == "after-the-shutdown"
    loaded = store.load("after-the-shutdown")
    assert loaded.episode_count == 30
    assert loaded.writer_model == "x-ai/grok-4-fast"
    assert loaded.language == "English"
    again = store.create({"title": "After the Shutdown", "format_id": "horror-narration"}, default_model="m")
    assert again.slug == "after-the-shutdown-2"
    assert {item["slug"] for item in store.list()} == {"after-the-shutdown", "after-the-shutdown-2"}


def test_missing_series_404(runtime):
    from app.writers.store import SeriesStore

    with pytest.raises(AtelierError) as info:
        SeriesStore(runtime.paths).load("nope")
    assert info.value.status_code == 404


def test_episode_roundtrip(runtime):
    from app.writers.store import SeriesStore

    store = SeriesStore(runtime.paths)
    slug = store.create({"title": "Fox Tales", "format_id": "sitcom-shorts"}, default_model="m").slug
    store.write_episode(slug, 2, "# T\n\n## A\n\ntext", {"edited": True})
    md, meta = store.read_episode(slug, 2)
    assert md == "# T\n\n## A\n\ntext"
    assert meta["edited"] is True
    assert store.read_episode(slug, 1) is None
    assert store.episode_numbers(slug) == [2]
