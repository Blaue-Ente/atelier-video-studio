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
