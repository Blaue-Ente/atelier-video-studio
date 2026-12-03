"""Music-video mode: song package, analysis on a synthetic beat, shot plan on bars, budget, writer, render, service."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from app.errors import ValidationFailed
from app.musicvideo.analysis import SR, SongAnalysis, align_lines, analyse
from app.musicvideo.package import SongPackage, load_package, parse_sections, section_kind
from app.musicvideo.render import frame_plan, render_clip, sync_report, write_lyrics_ass
from app.musicvideo.script import BATCH, clean_prompt, full_prompt, write_script
from app.musicvideo.shots import Shot, fit_budget, plan_shots

LYRICS = """[Intro]

[Verse 1]
Градът заспива под дъжда
светят прозорци в тъмнина

[Chorus]
Нощни светлини, водете ме до теб
през улици и сенки

[Outro]
До твоята врата
"""


def click_track(bpm: float = 120.0, seconds: float = 40.0, first_downbeat: float = 0.5, beats_per_bar: int = 4,
                loud_from: float = 0.0) -> np.ndarray:
    """Kick on every beat, twice as loud on the bar line; louder overall after `loud_from`."""
    t = np.arange(int(seconds * SR)) / SR
    out = np.zeros_like(t, dtype=np.float32)
    period = 60.0 / bpm
    k = 0
    beat = first_downbeat
    burst = np.exp(-np.arange(int(0.08 * SR)) / (0.012 * SR)) * np.sin(2 * np.pi * 60 * np.arange(int(0.08 * SR)) / SR)
    while beat < seconds - 0.1:
        gain = 1.0 if k % beats_per_bar == 0 else 0.45
        gain *= 1.0 if beat >= loud_from else 0.4
        i = int(beat * SR)
        out[i:i + burst.size] += (gain * burst[: out.size - i]).astype(np.float32)
        k += 1
        beat += period
    out += (np.random.default_rng(1).standard_normal(out.size) * 0.002).astype(np.float32)
    return out


def package(tmp_path: Path, **kw) -> SongPackage:
    audio = tmp_path / "master.wav"
    audio.write_bytes(b"")
    return SongPackage(folder=tmp_path, title="Нощни светлини", audio=audio, lyrics=kw.pop("lyrics", LYRICS),
                       bpm=kw.pop("bpm", 120.0), genre="synthwave", prompt="synthwave pop, night drive", **kw)


# ---------------------------------------------------------------- package

def test_schema_package_loads_relative_files(tmp_path):
    (tmp_path / "master.wav").write_bytes(b"RIFF")
    (tmp_path / "vocals.wav").write_bytes(b"RIFF")
    (tmp_path / "song.json").write_text(json.dumps({
        "schema": "meloforge.song/1", "title": "Кръчма", "bpm": 96, "timesignature": "3", "duration": 150.2,
        "lyrics": LYRICS, "language": "bg", "files": {"master": "master.wav", "vocals": "vocals.wav"},
        "lyric_timing": [{"start": 1, "end": 2, "text": "ред"}, {"start": 1, "text": "без край"}],
    }), encoding="utf-8")
    pkg = load_package(tmp_path)
    assert pkg.title == "Кръчма" and pkg.bpm == 96 and pkg.beats_per_bar == 3
    assert pkg.vocals.name == "vocals.wav" and pkg.audio.name == "master.wav"
    assert pkg.lyric_timing == [{"start": 1.0, "end": 2.0, "text": "ред"}]  # the line without an end is dropped


def test_package_refuses_files_outside_its_folder(tmp_path):
    (tmp_path / "song.json").write_text(json.dumps({"schema": "meloforge.song/1",
                                                    "files": {"master": "../secret.wav"}}), encoding="utf-8")
    with pytest.raises(ValidationFailed):
        load_package(tmp_path)


def test_legacy_meloforge_song_folder(tmp_path):
    (tmp_path / "master.mp3").write_bytes(b"ID3")
    (tmp_path / "lyrics.txt").write_text(LYRICS, encoding="utf-8")
    (tmp_path / "song.json").write_text(json.dumps({"job_id": "abc", "payload": {"title": "Нощни"},
                                                    "metadata": {"bpm": 104, "timesignature": "4", "genres": "N/A"}}),
                                        encoding="utf-8")
    pkg = load_package(tmp_path)
    assert (pkg.title, pkg.bpm, pkg.genre, pkg.song_id) == ("Нощни", 104, "", "abc")
    assert "[Chorus]" in pkg.lyrics


def test_sections_and_kinds():
    blocks = parse_sections(LYRICS)
    assert [b["tag"] for b in blocks] == ["Intro", "Verse 1", "Chorus", "Outro"]
    assert blocks[0]["lines"] == [] and len(blocks[1]["lines"]) == 2
    assert [section_kind(t) for t in ("Pre-Chorus", "Chorus 2", "Bridge", "Outro", "Verse 2")] == [
        "prechorus", "chorus", "bridge", "outro", "verse"]


# ---------------------------------------------------------------- analysis

def test_beat_grid_and_bars_follow_the_kick(tmp_path):
    analysis = analyse(package(tmp_path, bpm=120.0), samples=click_track(first_downbeat=0.5))
    assert analysis.bpm == pytest.approx(120.0, rel=0.01)
    assert analysis.bar_seconds == pytest.approx(2.0, rel=0.01)
    # Bar lines sit on the loud kicks (0.5 + 2k), not on the off-beats.
    inner = [b for b in analysis.bars[1:8]]
    assert all(min(abs(b - (0.5 + 2 * k)) for k in range(30)) < 0.04 for b in inner)


def test_bpm_is_estimated_when_missing(tmp_path):
    analysis = analyse(package(tmp_path, bpm=None), samples=click_track(bpm=100.0))
    assert analysis.bpm == pytest.approx(100.0, rel=0.03)
    assert any("estimated" in w for w in analysis.warnings)


def test_sections_cover_the_song_in_order(tmp_path):
    analysis = analyse(package(tmp_path), samples=click_track(loud_from=20.0))
    kinds = [s.kind for s in analysis.sections]
    assert kinds[0] == "intro" and "chorus" in kinds and kinds[-1] == "outro"
    assert analysis.sections[0].start == 0 and analysis.sections[-1].end == pytest.approx(analysis.duration)
    for a, b in zip(analysis.sections, analysis.sections[1:]):
        assert a.end == pytest.approx(b.start)
    lines = [l for s in analysis.sections for l in s.lines]
    assert [l.text for l in lines][0] == "Градът заспива под дъжда" and len(lines) == 5
    assert all(a.start <= b.start for a, b in zip(lines, lines[1:]))
    assert analysis.lyric_source == "estimate"


def test_whisper_only_runs_on_a_vocal_stem(tmp_path):
    heard = []

    def recogniser(path, language):
        heard.append(path.name)
        return [("Градът", 6.0, 6.4), ("заспива", 6.4, 7.0), ("под", 7.0, 7.2), ("дъжда", 7.2, 8.0),
                ("светят", 9.0, 9.5), ("прозорци", 9.5, 10.0), ("в", 10.0, 10.1), ("тъмнина", 10.1, 11.0),
                ("Вношни", 20.1, 20.6), ("светлини", 20.6, 21.2), ("водете", 21.2, 21.6), ("ме", 21.6, 21.7),
                ("до", 21.7, 21.8), ("теб", 21.8, 22.3), ("през", 23.0, 23.3), ("улици", 23.3, 23.8),
                ("и", 23.8, 23.9), ("сенки", 23.9, 24.6)]

    mix_only = analyse(package(tmp_path), samples=click_track(), recogniser=recogniser)
    assert heard == [] and mix_only.lyric_source == "estimate"  # the full mix is not trusted

    vocals = tmp_path / "vocals.wav"
    vocals.write_bytes(b"")
    stem = analyse(package(tmp_path, vocals=vocals), samples=click_track(), recogniser=recogniser)
    assert heard == ["vocals.wav"] and stem.lyric_source == "whisper-vocals"
    lines = {l.text: l for s in stem.sections for l in s.lines}
    assert lines["Градът заспива под дъжда"].start == pytest.approx(6.0)
    chorus = lines["Нощни светлини, водете ме до теб"]
    assert chorus.start == pytest.approx(20.1) and chorus.confidence > 0.9  # "Вношни" is a loose match


def test_align_lines_ignores_misheard_words():
    times = align_lines(["едно две три", "четири пет"],
                        [("едно", 1, 1.5), ("дфе", 1.5, 2), ("три", 2, 2.5), ("мляко", 3, 3.4), ("пет", 4, 4.5)])
    assert times[0][0] == 1 and times[0][1] == 2.5
    assert times[1][0] == 4 and times[1][2] == pytest.approx(0.5)


# ---------------------------------------------------------------- shots + budget

@pytest.fixture
def analysis(tmp_path) -> SongAnalysis:
    return analyse(package(tmp_path), samples=click_track(seconds=60.0, loud_from=20.0))


def test_shots_cover_the_song_and_cut_on_bars(analysis):
    shots = plan_shots(analysis, "mixed")
    assert shots[0].start == 0 and shots[-1].end == pytest.approx(analysis.duration)
    for a, b in zip(shots, shots[1:]):
        assert a.end == pytest.approx(b.start)
        assert min(abs(b.start - bar) for bar in analysis.bars) < 1e-6  # every cut is a bar line
    chorus = [s for s in shots if s.kind == "chorus"]
    verse = [s for s in shots if s.kind == "verse"]
    assert chorus and all(s.motion == "video" for s in chorus)
    assert max(s.duration for s in chorus) <= max(s.duration for s in verse)  # choruses cut faster


def test_modes(analysis):
    assert all(s.motion == "still" for s in plan_shots(analysis, "stills"))
    assert all(s.motion == "video" for s in plan_shots(analysis, "video"))
    with pytest.raises(ValueError):
        plan_shots(analysis, "slideshow")


def test_budget_turns_the_least_important_clips_into_stills(analysis):
    shots = plan_shots(analysis, "video")
    total, downgraded = fit_budget(shots, still_cost=0.01, video_cost_per_second=0.015, fixed_cost=0.1, budget=0.5)
    assert total <= 0.5 and downgraded
    kept = [s for s in shots if s.motion == "video"]
    dropped = [s for s in shots if s.id in downgraded]
    assert min(s.energy + (1 if s.kind == "chorus" else 0) for s in kept) >= max(
        s.energy + (1 if s.kind == "chorus" else 0) for s in dropped) - 0.51


def test_frame_plan_never_drifts():
    shots = [Shot(id=f"s{i}", section_id="x", kind="verse", start=i * 2.3077, end=(i + 1) * 2.3077,
                  bar_start=i, bar_end=i + 1, energy=0.5) for i in range(80)]
    frames = frame_plan(shots, 30)
    assert sum(frames) == round(80 * 2.3077 * 30)


# ---------------------------------------------------------------- writer

class FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    async def complete(self, *, model, system, user, schema, **kw):
        self.calls.append(json.loads(user))
        if isinstance(self.reply, Exception):
            raise self.reply
        return schema.model_validate(self.reply), "ok"


async def test_writer_fills_every_slot_and_keeps_the_cast(analysis, tmp_path):
    shots = plan_shots(analysis, "mixed")
    reply = {"concept": "Мъж върви в дъжда.", "look": "wet neon reflections, teal and amber",
             "cast": [{"id": "ivan", "name": "Ivan", "look": "40s, grey coat, stubble"}],
             "shots": [{"id": shots[0].id, "prompt": "a man under a streetlamp in rain", "subject": "ivan",
                        "camera": "wide"},
                       {"id": shots[1].id, "prompt": "rain on a window", "subject": ["nobody"]}]}
    llm = FakeLLM(reply)
    script = await write_script(llm, "anthropic/x", package(tmp_path), analysis, shots, notes="без пушене")
    brief = llm.calls[0]
    assert brief["producer_notes"] == "без пушене" and len(brief["slots"]) == min(BATCH, len(shots))
    assert any(line.endswith("Градът заспива под дъжда") for s in brief["sections"] for line in s["lyrics"])
    assert script["source"] == "llm" and len(script["missing"]) == len(shots) - 2
    assert shots[0].subject == ["ivan"] and shots[1].subject == []  # unknown cast ids are dropped
    prompt = full_prompt(shots[0], script)
    assert "grey coat" in prompt and "teal and amber" in prompt and "wide shot" in prompt
    assert all(s.prompt for s in shots)  # missing slots get the fallback


async def test_writer_failure_still_gives_a_clip(analysis, tmp_path):
    shots = plan_shots(analysis, "stills")
    script = await write_script(FakeLLM(RuntimeError("down")), "m", package(tmp_path), analysis, shots)
    assert script["source"] == "fallback" and "RuntimeError" in script["status"]
    assert all(s.prompt for s in shots)


# ---------------------------------------------------------------- render (real ffmpeg)

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@needs_ffmpeg
def test_render_is_exactly_as_long_as_the_song(tmp_path, analysis):
    from app.ffmpeg_util import Ffmpeg

    ff = Ffmpeg()
    audio = tmp_path / "song.wav"
    subprocess.run([ff.binary, "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=9",
                    str(audio)], check=True)
    still = tmp_path / "still.png"
    clip = tmp_path / "clip.mp4"
    subprocess.run([ff.binary, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:duration=1",
                    "-frames:v", "1", str(still)], check=True)
    subprocess.run([ff.binary, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=24:duration=2",
                    "-pix_fmt", "yuv420p", str(clip)], check=True)
    short = SongAnalysis(duration=9.0, bpm=120, beats_per_bar=4, beats=[i * 0.5 for i in range(18)],
                         bars=[0.0, 2.0, 4.0, 6.0, 8.0], bar_energy=[0.2, 0.5, 1, 0.8, 0.3], sections=analysis.sections[:0],
                         lyric_source="estimate")
    shots = [Shot(id="sh001", section_id="a", kind="intro", start=0, end=4, bar_start=0, bar_end=2, energy=0.3),
             Shot(id="sh002", section_id="b", kind="chorus", start=4, end=6, bar_start=2, bar_end=3, energy=1, motion="video"),
             Shot(id="sh003", section_id="c", kind="outro", start=6, end=9, bar_start=3, bar_end=5, energy=0.3)]
    sources = {"sh001": (still, False), "sh002": (clip, True), "sh003": (still, False)}
    result = render_clip(ff, shots=shots, sources=sources, audio=audio, analysis=short, work_dir=tmp_path / "w",
                         dest=tmp_path / "out.mp4")
    assert result["frames"] == 270
    assert ff.probe_duration(Path(result["path"])) == pytest.approx(9.0, abs=0.1)
    report = sync_report(shots, short)
    assert report["drift_ms"] == 0 and report["max_cut_offset_ms"] < 40


def test_lyrics_subtitles_have_every_line(tmp_path, analysis):
    path = write_lyrics_ass(analysis, tmp_path / "l.ass", 1280, 720)
    text = path.read_text(encoding="utf-8")
    assert text.count("Dialogue:") == 5 and "Градът заспива под дъжда" in text


def test_lyric_lines_show_early_and_never_overlap():
    from app.musicvideo.analysis import LyricLine
    from app.musicvideo.render import lyric_display_spans

    spans = lyric_display_spans([LyricLine("а", 10.0, 12.0), LyricLine("б", 12.1, 14.0), LyricLine("в", 30.0, 31.0)])
    assert spans[0] == (9.75, 11.85, "а")   # early, handed over to the next line
    assert spans[1] == (11.85, 15.2, "б")   # instrumental gap: held only LYRIC_HOLD s
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))


# ---------------------------------------------------------------- service + API

@pytest.fixture
def song_dir(tmp_path):
    folder = tmp_path / "song"
    folder.mkdir()
    ff = shutil.which("ffmpeg")
    if not ff:
        pytest.skip("ffmpeg not installed")
    import soundfile

    soundfile.write(str(folder / "master.wav"), click_track(seconds=30.0, loud_from=12.0), SR)
    (folder / "song.json").write_text(json.dumps({"schema": "meloforge.song/1", "title": "Тест", "bpm": 120,
                                                  "timesignature": "4", "lyrics": LYRICS,
                                                  "files": {"master": "master.wav"}}), encoding="utf-8")
    return folder


def _service(runtime, monkeypatch, reply=None):
    service = runtime.musicvideo
    monkeypatch.setattr(runtime.montage, "llm", FakeLLM(reply or {"concept": "c", "look": "l", "shots": []}))
    rendered = {}

    def fake_render(ffmpeg, **kw):
        rendered.update(kw)
        kw["dest"].parent.mkdir(parents=True, exist_ok=True)
        kw["dest"].write_bytes(b"mp4")
        return {"path": str(kw["dest"]), "frames": 900, "seconds": 30.0}

    monkeypatch.setattr("app.musicvideo.service.render_clip", fake_render)
    return service, rendered


OPTS = {"image_provider": "fake-image", "image_model": "fake/image", "video_provider": "fake",
        "video_model": "fake/demo", "writer_model": "fake/writer", "still_motion": "kenburns"}


async def test_nothing_is_spent_before_confirm_then_clip_is_made(runtime, monkeypatch, song_dir, fake_image_provider,
                                                                 fake_provider):
    service, rendered = _service(runtime, monkeypatch)
    created = await service.create({"song_dir": str(song_dir), "mode": "mixed", "budget_usd": 5, **OPTS})
    assert created["status"] == "needs_confirm" and created["estimate"]["known"]
    assert fake_image_provider.submitted == [] and fake_provider.submitted == []
    done = await service.confirm(created["project"], wait=True)
    assert done["status"] == "done", done["error"]
    shots = done["shots"]
    assert len(fake_image_provider.submitted) == len(shots)
    moving = [s for s in shots if s["motion"] == "video"]
    assert moving and len(fake_provider.submitted) == len(moving)
    assert all(s["video_path"] for s in moving)
    assert rendered["audio"].name == "master.wav"
    assert {sid for sid, (_p, is_video) in rendered["sources"].items() if is_video} == {s["id"] for s in moving}
    assert done["outputs"]["video"].endswith(".mp4") and done["sync_report"]["drift_ms"] == 0
    assert done["spent_usd"] > 0


async def test_budget_is_never_exceeded(runtime, monkeypatch, song_dir, fake_provider):
    service, _ = _service(runtime, monkeypatch)
    created = await service.create({"song_dir": str(song_dir), "mode": "video", "budget_usd": 1.2, **OPTS})
    est = created["estimate"]
    assert est["fits_budget"] and est["amount_usd"] <= 1.2 and est["downgraded_to_stills"]
    done = await service.confirm(created["project"], wait=True)
    assert done["spent_usd"] <= 1.2 + 1e-9


async def test_too_small_budget_refuses_to_start(runtime, monkeypatch, song_dir):
    service, _ = _service(runtime, monkeypatch)
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 0.01, **OPTS})
    assert created["estimate"]["fits_budget"] is False
    with pytest.raises(ValidationFailed):
        await service.confirm(created["project"])


async def test_local_only_forces_stills(runtime, monkeypatch, song_dir):
    service, _ = _service(runtime, monkeypatch)
    created = await service.create({"song_dir": str(song_dir), "mode": "mixed", "local_only": True,
                                    "image_provider": "fake-image", "image_model": "fake/image"})
    assert created["options"]["mode_used"] == "stills"
    assert all(s["motion"] == "still" for s in created["shots"])
    assert any("Безплатният режим" in w for w in created["warnings"])


def test_api_create_status_and_missing_video(client, runtime, monkeypatch, song_dir):
    _service(runtime, monkeypatch)
    res = client.post("/api/musicvideo", json={"song_dir": str(song_dir), "mode": "stills", **OPTS})
    assert res.status_code == 200, res.text
    name = res.json()["project"]
    got = client.get(f"/api/musicvideo/{name}").json()
    assert got["status"] == "needs_confirm" and got["sections"]
    assert client.get(f"/api/musicvideo/{name}/video").status_code == 404
    assert client.get("/api/musicvideo/nope-not-here").status_code == 404
    assert any(c["project"] == name for c in client.get("/api/musicvideo").json()["clips"])
    assert client.post("/api/musicvideo", json={"mode": "stills"}).status_code == 400


def test_picture_prompts_never_carry_lyrics_or_cyrillic():
    assert clean_prompt("An old man, Цеко, sits by the window") == "An old man, sits by the window"
    assert clean_prompt("a toast, 'Наздраве, бре, братя', glasses up") == "a toast, glasses up"
    assert clean_prompt('neon sign reading "Nosht", rain') == "neon sign reading, rain"


async def test_skipped_slots_borrow_a_written_neighbour_not_the_lyrics(analysis, tmp_path):
    shots = plan_shots(analysis, "stills")
    first = shots[0]
    reply = {"concept": "c", "look": "warm amber", "cast": [{"id": "tseko", "name": "Цеко", "look": "old man, grey cap"}],
             "shots": [{"id": first.id, "prompt": "Цеко raises a glass in a smoky tavern", "subject": ["tseko"],
                        "camera": "medium"}]}
    llm = FakeLLM(reply)
    script = await write_script(llm, "ollama:small", package(tmp_path), analysis, shots)
    assert len(llm.calls) >= 2 and "already_decided" in llm.calls[-1]  # later batches keep the same concept
    lyrics = {l.text for s in analysis.sections for l in s.lines}
    for shot in shots:
        prompt = full_prompt(shot, script)
        assert not any(line in prompt for line in lyrics)
        assert not any("Ѐ" <= ch <= "ӿ" for ch in prompt)
        assert "no text" in prompt
    assert shots[0].prompt == "raises a glass in a smoky tavern"
    assert "old man, grey cap" in full_prompt(shots[0], script)


def test_two_clips_of_one_song_never_share_a_file_name():
    from app.musicvideo.service import clip_file_name

    a = {"name": "кръчмата-на-цеко-20261125-230555", "title": "Кръчмата на Цеко",
         "options": {"mode": "stills", "mode_used": "stills", "aspect": "16:9"}}
    b = {**a, "name": "кръчмата-на-цеко-20261126-051729", "options": {"mode": "mixed", "aspect": "16:9"}}
    assert clip_file_name(a) == "Кръчмата на Цеко - клип кадри 16x9 20261125-230555.mp4"
    assert clip_file_name(a) != clip_file_name(b)
    assert clip_file_name({**a, "name": "my-clip"}).endswith("my-clip.mp4")


async def test_crowds_are_locals_of_the_song_not_one_default_face(analysis, tmp_path):
    shots = plan_shots(analysis, "stills")
    llm = FakeLLM({"concept": "c", "look": "warm", "cast": [], "shots": [{"id": shots[0].id, "prompt": "friends drink"},
                                                                         {"id": shots[1].id, "prompt": "fog over the river"}]})
    script = await write_script(llm, "m", package(tmp_path), analysis, shots)
    assert "Bulgarian" in llm.calls[0]["song"]["people"]
    prompt = full_prompt(shots[0], script)
    assert "the people: Bulgarian and Balkan locals" in prompt and "varied ages" in prompt
    assert "Bulgarian" not in full_prompt(shots[1], script)  # an empty landscape does not get a crowd


def test_package_lyric_timing_is_used_with_full_confidence(tmp_path):
    timing = [{"start": 6.0, "end": 8.0, "text": "Градът заспива под дъжда", "heard": True},
              {"start": 9.0, "end": 11.0, "text": "светят прозорци в тъмнина", "heard": True},
              {"start": 20.0, "end": 22.5, "text": "Нощни светлини, водете ме до теб", "heard": True},
              {"start": 23.0, "end": 24.6, "text": "през улици и сенки", "heard": False}]
    a = analyse(package(tmp_path, lyric_timing=timing), samples=click_track())
    assert a.lyric_source == "package"
    lines = {l.text: l for s in a.sections for l in s.lines}
    assert lines["Градът заспива под дъжда"].start == pytest.approx(6.0)
    assert lines["Градът заспива под дъжда"].end == pytest.approx(8.0)
    assert lines["през улици и сенки"].confidence == pytest.approx(1.0)


def test_package_word_times_reach_the_lines(tmp_path):
    words = [{"text": "Градът", "start": 6.0, "end": 6.4}, {"text": "заспива", "start": 6.5, "end": 7.1},
             {"text": "под", "start": 7.2, "end": 7.4}, {"text": "дъжда", "start": 7.5, "end": 8.0}]
    (tmp_path / "master.wav").write_bytes(b"RIFF")
    (tmp_path / "song.json").write_text(json.dumps({
        "schema": "meloforge.song/1", "lyrics": LYRICS, "files": {"master": "master.wav"},
        "lyric_timing": [{"start": 6.0, "end": 8.0, "text": "Градът заспива под дъжда", "words": words + [{"text": "x"}]},
                         {"start": 9.0, "end": 11.0, "text": "светят прозорци в тъмнина"}],
    }), encoding="utf-8")
    loaded = load_package(tmp_path)
    assert loaded.lyric_timing[0]["words"] == words and "words" not in loaded.lyric_timing[1]
    a = analyse(package(tmp_path, lyric_timing=loaded.lyric_timing), samples=click_track())
    lines = {l.text: l for s in a.sections for l in s.lines}
    assert [w["start"] for w in lines["Градът заспива под дъжда"].words] == [6.0, 6.5, 7.2, 7.5]
    assert lines["светят прозорци в тъмнина"].words == []
    again = SongAnalysis.from_dict(a.to_dict())  # saved and loaded with the clip project
    assert {l.text: l for s in again.sections for l in s.lines}["Градът заспива под дъжда"].words == lines["Градът заспива под дъжда"].words


async def test_repeated_prompts_become_detail_inserts(analysis, tmp_path):
    shots = plan_shots(analysis, "stills")
    same = "an old man raises a glass in a smoky tavern"
    llm = FakeLLM({"concept": "c", "look": "warm", "shots": [{"id": s.id, "prompt": same} for s in shots]})
    await write_script(llm, "m", package(tmp_path), analysis, shots)
    assert shots[0].prompt == same
    assert len({s.prompt for s in shots}) == min(len(shots), 1 + 6)
    assert all(a.prompt != b.prompt for a, b in zip(shots, shots[1:]))


# ---------------------------------------------------------------- lip-sync

def test_lipsync_billing_rules():
    from app.musicvideo.lipsync import LipsyncModel

    kling = LipsyncModel("k", "K", "fal", "video", "per_5_seconds", 0.014)
    assert kling.cost(3.0) == pytest.approx(0.07) and kling.cost(6.0) == pytest.approx(0.14)
    h3 = LipsyncModel("h", "H", "fal", "image", "per_second", 0.05, min_audio=5.0)
    assert h3.cost(2.3) == pytest.approx(0.25)  # pays at least the 5 s it needs
    assert LipsyncModel("l", "L", "fal", "video", "flat", 0.20).cost(30) == pytest.approx(0.20)


def test_catalog_cheapest_first_and_local_needs_a_big_gpu(runtime):
    from app.musicvideo.lipsync import catalog, refresh_prices

    refresh_prices(runtime.paths, fetch=lambda: {"items": [
        {"id": "fal-ai/kling-video/lipsync/audio-to-video", "pricingInfoOverride": "priced **$0.02** per input second"}]})
    models = catalog(runtime.paths, gpu_gb=4.0)
    available = [m for m in models if m["available"]]
    assert available[0]["id"] == "fal-ai/kling-video/lipsync/audio-to-video"
    assert available[0]["price"] == 0.02 and available[0]["example_5s_usd"] == pytest.approx(0.10)
    local = {m["id"]: m for m in models}["local/musetalk-1.5"]
    assert not local["available"] and "8 GB" in local["why_not"]
    assert models.index(local) > models.index(available[-1])
    assert not catalog(runtime.paths, gpu_gb=4.0, has_fal_key=False)[0]["available"]


def test_singing_lines_get_one_close_up_lasting_the_line(analysis):
    from app.musicvideo.lipsync import mark_singing

    shots = mark_singing(plan_shots(analysis, "mixed"), analysis, max_count=2)
    singing = [s for s in shots if s.sing]
    assert len(singing) == 2 and all(s.kind == "chorus" for s in singing)
    lines = {l.text: l for s in analysis.sections for l in s.lines}
    for shot in singing:
        line = lines[shot.lyrics[0]]
        assert shot.start <= line.start + 0.5 and shot.end >= min(line.end, shot.start + 8.0) - 0.5
        assert shot.motion == "still"
    assert [s.id for s in shots] == [f"sh{i:03d}" for i in range(1, len(shots) + 1)]
    for a, b in zip(shots, shots[1:]):
        assert a.end == pytest.approx(b.start)  # merging keeps the cut list gapless


def test_singing_prompt_is_a_single_close_up():
    shot = Shot(id="sh001", section_id="a", kind="chorus", start=0, end=3, bar_start=0, bar_end=1, energy=1,
                prompt="Mito raises a glass", subject=["mito", "tosho"], sing=True)
    script = {"look": "warm", "people": "Balkan locals",
              "cast": [{"id": "mito", "look": "30s, green sweater"}, {"id": "tosho", "look": "70s, red accordion"}]}
    prompt = full_prompt(shot, script)
    assert prompt.startswith("close-up portrait of one person singing")
    assert "green sweater" in prompt and "red accordion" not in prompt


class FakeLipsync:
    def __init__(self):
        self.calls = []

    async def run(self, model, picture, audio, dest):
        self.calls.append((model.id, picture.name, audio.name))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"lipsynced")
        return dest


async def test_lipsync_is_estimated_then_run_on_the_singing_shots(runtime, monkeypatch, song_dir):
    service, rendered = _service(runtime, monkeypatch)
    vocals = song_dir / "vocals.wav"
    shutil.copy(song_dir / "master.wav", vocals)
    meta = json.loads((song_dir / "song.json").read_text(encoding="utf-8"))
    meta["files"]["vocals"] = "vocals.wav"
    (song_dir / "song.json").write_text(json.dumps(meta), encoding="utf-8")
    runtime.secrets.set("fal", "test-key-not-real")
    fake = FakeLipsync()
    service.lipsync_runner = fake
    service.recogniser = lambda path, language: []  # no Whisper on a click track
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS,
                                    "lipsync_model": "fal-ai/kling-video/lipsync/audio-to-video", "lipsync_max": 2})
    singing = [s for s in created["shots"] if s["sing"]]
    assert 1 <= len(singing) <= 2  # a close-up that already covers the next line takes it too
    lip = next(b for b in created["estimate"]["breakdown"] if b["item"] == "lip-sync")
    expected = sum(0.07 * -(-(s["end"] - s["start"]) // 5) for s in singing)  # billed per started 5 s
    assert lip["count"] == len(singing) and lip["usd"] == pytest.approx(expected)
    assert fake.calls == []  # nothing before confirm
    done = await service.confirm(created["project"], wait=True)
    assert done["status"] == "done", done["error"]
    assert len(fake.calls) == len(singing) and all(c[0] == "fal-ai/kling-video/lipsync/audio-to-video" for c in fake.calls)
    assert all(c[1] == "face.mp4" and c[2] == "voice.wav" for c in fake.calls)
    sung_ids = {s["id"] for s in done["shots"] if s["sing"]}
    assert {sid for sid, (path, is_video) in rendered["sources"].items() if is_video} == sung_ids
    assert all(rendered["sources"][sid][0].name == "lipsync.mp4" for sid in sung_ids)


async def test_local_lipsync_model_is_refused_until_installed(runtime, monkeypatch, song_dir):
    service, _ = _service(runtime, monkeypatch)
    with pytest.raises(ValidationFailed):
        await service.create({"song_dir": str(song_dir), "mode": "stills", **OPTS, "lipsync_model": "local/musetalk-1.5"})


# ---------------------------------------------------------------- 2.5D parallax

def _gradient_depth(rgb):
    """Fake depth: the bottom of the picture is near, the top is far."""
    h, w = rgb.shape[:2]
    return np.repeat(np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None], w, axis=1)


@needs_ffmpeg
def test_parallax_moves_near_things_more_than_far_things(tmp_path):
    from PIL import Image

    from app.parallax import render_parallax

    ramp = np.repeat(np.linspace(0, 255, 640, dtype=np.float32)[None, :], 360, axis=0)  # brightness = x position
    Image.fromarray(np.stack([ramp] * 3, axis=-1).astype(np.uint8)).save(tmp_path / "still.png")
    dest = render_parallax(tmp_path / "still.png", tmp_path / "p.mp4", frames=24, width=320, height=180, fps=24,
                           move="truck_right", depth_fn=_gradient_depth)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(dest), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         capture_output=True, check=True).stdout
    video = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 180, 320).astype(np.float32)
    assert video.shape[0] == 24
    change = np.abs(video[-1] - video[0])[:, 40:280]  # a shift shows as a brightness change on the ramp
    assert change[150:170].mean() > change[5:25].mean() * 1.5  # the near bottom slid more than the far top


def test_still_motion_default_follows_the_model_on_disk(monkeypatch):
    from app.musicvideo.service import MusicVideoService

    monkeypatch.setattr("app.parallax.model_available", lambda: False)
    assert MusicVideoService._still_motion(None) == "kenburns"
    with pytest.raises(ValidationFailed):
        MusicVideoService._still_motion("parallax")
    monkeypatch.setattr("app.parallax.model_available", lambda: True)
    assert MusicVideoService._still_motion("") == "parallax"


async def test_parallax_clips_feed_the_render_for_every_still(runtime, monkeypatch, song_dir):
    service, rendered = _service(runtime, monkeypatch)
    monkeypatch.setattr("app.parallax.model_available", lambda: True)
    made = []

    def fake_parallax(picture, dest, *, frames, width, height, fps, move, strength, depth_fn, ffmpeg_binary):
        made.append((frames, move))
        dest.write_bytes(b"mp4")
        return dest

    monkeypatch.setattr("app.parallax.render_parallax", fake_parallax)
    service.depth_fn = _gradient_depth
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", **OPTS, "still_motion": "parallax"})
    done = await service.confirm(created["project"], wait=True)
    assert done["status"] == "done", done["error"]
    shots = done["shots"]
    moving = [sid for sid, (path, is_video) in rendered["sources"].items() if is_video]
    assert len(made) == len(moving) and 1 <= len(moving) <= round(len(shots) * 0.35) + 1
    order = [s["id"] for s in shots]
    picked = sorted(order.index(sid) for sid in moving)
    assert all(b - a > 1 for a, b in zip(picked, picked[1:]))  # never two parallax shots in a row


def test_parallax_goes_to_wide_and_opening_shots_not_quick_chorus_cuts():
    from app.musicvideo.service import choose_parallax

    def shot(i, kind, length, camera="medium", section=None):
        return Shot(id=f"sh{i:03d}", section_id=section or kind, kind=kind, start=i * 3.0, end=i * 3.0 + length,
                    bar_start=i, bar_end=i + 1, energy=0.5, camera=camera)

    shots = [shot(0, "intro", 6.5, "wide"), shot(1, "intro", 6.5), shot(2, "verse", 4.5), shot(3, "verse", 4.5),
             shot(4, "chorus", 2.3), shot(5, "chorus", 2.3), shot(6, "chorus", 2.3), shot(7, "chorus", 2.3),
             shot(8, "verse", 4.5, section="verse2"), shot(9, "outro", 7.0)]
    chosen = choose_parallax(shots, share=0.35)
    assert {"sh000", "sh009"} <= chosen and len(chosen) == 4
    assert not chosen & {"sh005", "sh006", "sh007"}
    assert choose_parallax(shots, share=0) == set()
    assert "sh000" not in choose_parallax(shots, share=0.35, skip={"sh000"})


def _song_form() -> SongAnalysis:
    from app.musicvideo.analysis import Section

    form = [("Intro", "intro", 0, 8), ("Verse 1", "verse", 8, 24), ("Chorus", "chorus", 24, 36),
            ("Verse 2", "verse", 36, 52), ("Chorus", "chorus", 52, 64), ("Outro", "outro", 64, 72)]
    sections = [Section(id=f"sec{k + 1:02d}", tag=tag, kind=kind, start=a, end=b, energy=0.5)
                for k, (tag, kind, a, b) in enumerate(form)]
    bars = [float(t) for t in range(0, 72, 2)]
    return SongAnalysis(duration=72.0, bpm=120.0, beats_per_bar=4, beats=[float(t) / 2 for t in range(144)], bars=bars,
                        bar_energy=[0.5] * len(bars), sections=sections, lyric_source="package")


def test_lyric_shots_cut_often_and_repeat_pictures_with_the_song():
    from app.musicvideo.shots import plan_lyric_shots

    shots = plan_lyric_shots(_song_form())
    assert shots[0].start == 0 and shots[-1].end == 72 and all(s.motion == "still" for s in shots)
    assert max(s.duration for s in shots) <= 4.0  # 1-2 bars
    looks = {s.look for s in shots}
    assert 8 <= len(looks) <= 12
    first, second = ([s.look for s in shots if s.section_id == sid] for sid in ("sec03", "sec05"))
    assert first == second  # the second chorus replays the first one's pictures
    verse1, verse2 = ([s.look for s in shots if s.section_id == sid] for sid in ("sec02", "sec04"))
    assert verse1 == verse2 and not set(verse1) & set(first)
    assert all(s.space in {"left", "right"} for s in shots)
    assert {s.space for s in plan_lyric_shots(_song_form(), portrait=True)} <= {"top", "bottom"}
    assert {s.space for s in shots if s.look == shots[0].look} == {shots[0].space}  # one empty side per picture


class FakeVork:
    def __init__(self):
        self.scenes = []

    def render(self, scene, out, *, timeout=0):
        self.scenes.append(json.loads(Path(scene).read_text(encoding="utf-8")))
        subprocess.run([shutil.which("ffmpeg"), "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=c=orange:s=320x180:r=30:d=30", str(out)], check=True)
        return Path(out)


async def test_lyrics_clip_pays_for_few_pictures_and_renders_one_vork_scene(runtime, monkeypatch, song_dir,
                                                                            fake_image_provider):
    monkeypatch.setattr("app.vork_engine.Vork.available", lambda self: (True, "vork"))
    service, rendered = _service(runtime, monkeypatch, {"concept": "c", "palette": "teal and gold",
                                                         "looks": [{"id": 0, "subject": "a lone tree on a hill"}]})
    service.vork = FakeVork()
    created = await service.create({"song_dir": str(song_dir), "mode": "lyrics", "budget_usd": 5, **OPTS})
    looks = {s["look"] for s in created["shots"]}
    assert created["options"]["mode_used"] == "lyrics" and all(s["motion"] == "still" for s in created["shots"])
    pictures = next(b for b in created["estimate"]["breakdown"] if b["item"] == "pictures")
    assert pictures["count"] == len(looks) < len(created["shots"])
    done = await service.confirm(created["project"], wait=True)
    assert done["status"] == "done", done["error"]
    assert len(fake_image_provider.submitted) == len(looks)  # one picture per look, reused by its shots
    assert not rendered  # the normal montage is not used
    scene = service.vork.scenes[0]
    assert len(scene["images"]) == len(looks)
    assert sum(1 for n in scene["nodes"] if n["type"] == "path" or n.get("children")) == len(done["shots"])
    assert any(n["type"] == "text" for n in scene["nodes"])
    assert "teal and gold" in done["shots"][0]["prompt"] and "lone tree" in done["script"]["looks"]["0"]
    assert Path(done["outputs"]["video"]).stat().st_size > 1000 and done["outputs"]["render"]["engine"] == "vork"


async def test_lyrics_clip_needs_vork(runtime, monkeypatch, song_dir):
    monkeypatch.setattr("app.vork_engine.Vork.available", lambda self: (False, "vork not found"))
    service, _ = _service(runtime, monkeypatch)
    with pytest.raises(ValidationFailed):
        await service.create({"song_dir": str(song_dir), "mode": "lyrics", **OPTS})


def test_lyric_scene_shows_each_word_when_it_is_sung():
    from app.musicvideo.analysis import LyricLine, Section
    from app.musicvideo.lyrics_clip import build_lyric_scene
    from app.musicvideo.shots import assign_looks

    words = [{"text": w, "start": t, "end": t + 0.3} for w, t in (("Градът", 1.0), ("заспива", 1.6), ("тихо", 2.4))]
    section = Section("sec01", "Verse", "verse", 0, 8, [LyricLine("Градът заспива тихо", 1.0, 2.7, 1.0, words)], 0.5)
    analysis = SongAnalysis(duration=8.0, bpm=120, beats_per_bar=4, beats=[], bars=[0, 2, 4, 6], bar_energy=[0.5] * 4,
                            sections=[section], lyric_source="package")
    shots = [Shot("sh001", "sec01", "verse", 0, 4, 0, 2, 0.5), Shot("sh002", "sec01", "verse", 4, 8, 2, 4, 0.5)]
    assign_looks(shots, analysis)
    scene = build_lyric_scene(shots, analysis, {s.look: f"look{s.look}.png" for s in shots}, width=1280, height=720,
                              fps=30, font="font.ttf")
    plates = [n for n in scene["nodes"] if n["type"] == "node"]
    assert [p["active"] for p in plates] == [[0.0, 4.0], [4.0, 8.0]]  # every picture exactly its shot
    assert all(p["children"][0]["fill"]["image"] in scene["images"] for p in plates)
    text = next(n for n in scene["nodes"] if n["type"] == "text")
    assert text["active"][0] == 0.75 and text["translation"][0] < 640  # 0.25 s early, on the empty left side
    tracks = {t["path"][1]: t["keys"] for t in text["animation"][0]["tracks"]}
    assert set(tracks) == {1, 2}  # the first word is there when the line shows
    assert tracks[1][1][0] == pytest.approx(1.6 - 0.06 - 0.75)  # in the line's own seconds


def test_lyric_scene_drops_punctuation_vork_would_show_too_early():
    # Vork reveals the letters of word i but always draws punctuation: "Хей, ___ , ___ !" before the words came.
    from app.musicvideo.analysis import LyricLine, Section
    from app.musicvideo.lyrics_clip import build_lyric_scene, display_word
    from app.musicvideo.shots import assign_looks

    assert [display_word(w) for w in ("Хей,", "„ти“", "там!", "—", "don't")] == ["Хей", "ти", "там", "", "don't"]
    words = [{"text": w, "start": t, "end": t + 0.3} for w, t in (("Хей,", 1.0), ("ти", 1.5), ("—", 1.8), ("там!", 2.0))]
    section = Section("sec01", "Verse", "verse", 0, 4, [LyricLine("Хей, ти — там!", 1.0, 2.4, 1.0, words)], 0.5)
    analysis = SongAnalysis(duration=4.0, bpm=120, beats_per_bar=4, beats=[], bars=[0, 2], bar_energy=[0.5] * 2,
                            sections=[section], lyric_source="package")
    shots = [Shot("sh001", "sec01", "verse", 0, 4, 0, 2, 0.5)]
    assign_looks(shots, analysis)
    scene = build_lyric_scene(shots, analysis, {0: "look0.png"}, width=1280, height=720, fps=30, font="font.ttf")
    text = next(n for n in scene["nodes"] if n["type"] == "text")
    assert text["content"] == "Хей ти там"
    tracks = {t["path"][1]: t["keys"][1][0] for t in text["animation"][0]["tracks"]}
    assert tracks == {1: pytest.approx(1.5 - 0.06 - 0.75), 2: pytest.approx(2.0 - 0.06 - 0.75)}  # "там" keeps its time


def test_lyrics_clip_file_stays_a_sensible_size_and_is_named_for_its_mode():
    from app.musicvideo.lyrics_clip import finish_command
    from app.musicvideo.service import clip_file_name

    command = finish_command("ffmpeg", "v.mp4", "a.wav", "out.mp4", duration=10)
    assert command[command.index("-maxrate") + 1] == "6M"
    name = clip_file_name({"title": "Песен", "name": "lyrics-test",
                           "options": {"mode_used": "lyrics", "aspect": "16:9"}})
    assert name.startswith("Песен - клип текстов 16x9")


def test_a_clip_running_in_another_process_is_not_called_interrupted(tmp_path):
    import os
    import subprocess
    import sys

    from app.musicvideo.service import MusicVideoService, process_alive

    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        service = MusicVideoService.__new__(MusicVideoService)
        service.root, service._tasks = tmp_path, {}
        (tmp_path / "c1").mkdir()
        project = {"name": "c1", "status": "running", "run_pid": other.pid}
        (tmp_path / "c1" / "project.json").write_text(json.dumps(project), encoding="utf-8")
        assert process_alive(other.pid) and service.load("c1")["status"] == "running"
    finally:
        other.kill()
        other.wait()
    assert not process_alive(other.pid) and service.load("c1")["status"] == "interrupted"
    assert process_alive(os.getpid())


def test_lyric_line_follows_the_empty_side_across_a_cut_and_counts_words_like_vork():
    from app.musicvideo.analysis import LyricLine, Section
    from app.musicvideo.lyrics_clip import build_lyric_scene, vork_pieces

    assert vork_pieces("Най-добрия") == ["Най", "добрия"] and vork_pieces("don't") == ["don't"]
    words = [{"text": w, "start": t, "end": t + 0.3} for w, t in (("Най-добрия", 1.0), ("на", 1.6), ("света", 2.4))]
    section = Section("sec01", "Verse", "verse", 0, 4, [LyricLine("Най-добрия на света", 1.0, 2.8, 1.0, words)], 0.5)
    analysis = SongAnalysis(duration=4.0, bpm=120, beats_per_bar=4, beats=[], bars=[0, 2], bar_energy=[0.5] * 2,
                            sections=[section], lyric_source="package")
    shots = [Shot("sh001", "sec01", "verse", 0, 2, 0, 1, 0.5, look=0, space="left"),
             Shot("sh002", "sec01", "verse", 2, 4, 1, 2, 0.5, look=1, space="right")]
    scene = build_lyric_scene(shots, analysis, {0: "a.png", 1: "b.png"}, width=1280, height=720, fps=30, font="f.ttf",
                              inks={1: "dark"})
    first, second = [n for n in scene["nodes"] if n["type"] == "text"]
    assert first["active"] == [0.75, 2.0] and second["active"][0] == 2.0
    assert first["translation"][0] < 640 < second["translation"][0]  # each part on its picture's empty side
    assert first["fill"] == "#fff8ec" and second["fill"] == "#1f1712"  # dark words on the light picture
    keys = {t["path"][1]: t["keys"][1][0] for t in first["animation"][0]["tracks"]}
    assert set(keys) == {2, 3}  # "Най" (0) and "добрия" (1) come with the line; "на" is Vork's word 2
    later = {t["path"][1]: t["keys"][1][0] for t in second["animation"][0]["tracks"]}
    assert set(later) == {3} and later[3] == pytest.approx(2.4 - 0.06 - 2.0)  # "на" is already sung after the cut


def test_read_space_finds_the_empty_half_of_a_picture(tmp_path):
    from PIL import Image, ImageDraw

    from app.musicvideo.lyrics_clip import read_space

    img = Image.new("RGB", (1280, 720), (235, 225, 200))
    draw = ImageDraw.Draw(img)
    for x in range(80, 600, 60):  # busy figures on the left
        draw.rectangle([x, 250, x + 30, 600], fill=(20, 40, 40))
    path = tmp_path / "p.png"
    img.save(path)
    assert read_space(str(path), portrait=False, planned="left") == ("right", "dark")


# ---------------------------------------------------------------- video model choice

async def test_clip_video_models_lists_only_usable_first_frame_models(runtime, fake_provider, monkeypatch):
    models = await runtime.musicvideo.video_models()
    assert sum(1 for m in models if m["default"]) == 1 and models[0]["default"]
    fake = next(m for m in models if m["provider"] == "fake")
    assert fake["model"] == "fake/demo" and fake["usd_per_second"] == pytest.approx(0.10)
    monkeypatch.setattr(type(fake_provider), "has_key", lambda self: False)   # no key -> not offered
    assert all(m["provider"] != "fake" for m in await runtime.musicvideo.video_models())


async def test_create_refuses_a_video_model_without_first_frame(runtime, monkeypatch, song_dir,
                                                                fake_image_provider, fake_provider):
    service, _ = _service(runtime, monkeypatch)
    monkeypatch.setattr(fake_provider.model, "supported_frame_images", [])     # text-to-video only
    with pytest.raises(ValidationFailed, match="начален кадър"):
        await service.create({"song_dir": str(song_dir), "mode": "mixed", "budget_usd": 5, **OPTS})


async def test_modal_ltx_has_no_automatic_backup(runtime):
    routes = await runtime.musicvideo._video_routes(
        {"video_provider": "modal-ltx", "video_model": "ltx-2.5-distilled-fp8", "video_fallback": None})
    assert routes == [("modal-ltx", "ltx-2.5-distilled-fp8")]


async def test_clip_video_models_skip_text_only_and_unpriced_models(runtime, fake_provider, monkeypatch):
    monkeypatch.setattr(fake_provider.model, "supported_frame_images", [])
    assert all(m["provider"] != "fake" for m in await runtime.musicvideo.video_models())
    monkeypatch.setattr(fake_provider.model, "supported_frame_images", ["first_frame"])
    monkeypatch.setattr(fake_provider.model, "pricing_skus", {})       # price unknown -> a clip could never be confirmed
    assert all(m["provider"] != "fake" for m in await runtime.musicvideo.video_models())


async def test_a_model_without_5_second_clips_is_priced_and_estimated(runtime, monkeypatch, song_dir,
                                                                    fake_image_provider, fake_provider):
    monkeypatch.setattr(fake_provider.model, "supported_durations", [6, 10])
    fake = next(m for m in await runtime.musicvideo.video_models() if m["provider"] == "fake")
    assert fake["usd_per_second"] == pytest.approx(0.10)
    service, _ = _service(runtime, monkeypatch)
    created = await service.create({"song_dir": str(song_dir), "mode": "mixed", "budget_usd": 5, **OPTS})
    assert created["estimate"]["known"]


# ---------------------------------------------------------------- fixes: lyric shift

def _shift_analysis() -> SongAnalysis:
    from app.musicvideo.analysis import LyricLine, Section

    verse = Section(id="v1", tag="Verse 1", kind="verse", start=0.0, end=10.0, lines=[
        LyricLine("едно две", 0.2, 2.0, 1.0, [{"text": "едно", "start": 0.2, "end": 1.0},
                                             {"text": "две", "start": 1.1, "end": 2.0}]),
        LyricLine("три", 3.0, 4.0, 1.0)])
    outro = Section(id="o1", tag="Outro", kind="outro", start=10.0, end=12.0, lines=[LyricLine("край", 11.0, 11.8, 1.0)])
    return SongAnalysis(duration=12.0, bpm=120, beats_per_bar=4, beats=[], bars=[0.0], bar_energy=[1.0],
                        sections=[verse, outro], lyric_source="package")


def test_shift_lines_moves_lines_and_words_and_stays_inside_the_song():
    from app.musicvideo.analysis import shift_lines

    original = _shift_analysis()
    shifted = shift_lines(original, {"all": 0.5, "lines": {"v1:0": -1.0, "o1:0": 2.0}})
    first, second = shifted.sections[0].lines
    assert first.start == 0.0 and first.end == pytest.approx(1.5)  # -0.5 overall: clamped at 0
    assert [w["start"] for w in first.words] == [0.0, pytest.approx(0.6)]
    assert second.start == pytest.approx(3.5) and second.end == pytest.approx(4.5)
    last = shifted.sections[1].lines[0]
    assert last.start == pytest.approx(12.0) and last.end == pytest.approx(12.0)  # clamped at the song's end
    assert original.sections[0].lines[0].start == 0.2  # the stored analysis is never changed


async def test_lyric_shift_rerenders_shifted_text_and_buys_nothing(runtime, monkeypatch, song_dir, fake_image_provider):
    service, rendered = _service(runtime, monkeypatch)
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS})
    done = await service.confirm(created["project"], wait=True)
    assert done["status"] == "done", done["error"]
    bought = len(fake_image_provider.submitted)
    before = [l.start for s in rendered["analysis"].sections for l in s.lines]
    line_key = f"{done['sections'][1]['id']}:0"
    again = await service.set_lyric_shift(created["project"], all_seconds=0.4, lines={line_key: -0.2},
                                          rerender=True, wait=True)
    assert again["status"] == "done", again["error"]
    assert len(fake_image_provider.submitted) == bought  # free: no new picture
    after = [l.start for s in rendered["analysis"].sections for l in s.lines]
    assert after[0] == pytest.approx(before[0] + 0.4 - 0.2) and after[-1] == pytest.approx(before[-1] + 0.4)
    assert again["lyric_shift"] == {"all": 0.4, "lines": {line_key: -0.2}}


async def test_lyric_shift_refuses_unknown_lines_and_big_jumps(runtime, monkeypatch, song_dir, fake_image_provider):
    service, _ = _service(runtime, monkeypatch)
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS})
    with pytest.raises(ValidationFailed):
        await service.set_lyric_shift(created["project"], all_seconds=0, lines={"nope:9": 1.0})
    with pytest.raises(ValidationFailed):
        await service.set_lyric_shift(created["project"], all_seconds=11, lines={})


def test_api_lyric_shift_validates_and_stores(client, runtime, monkeypatch, song_dir):
    service, _ = _service(runtime, monkeypatch)
    import asyncio

    created = asyncio.run(service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS}))
    res = client.post(f"/api/musicvideo/{created['project']}/lyric-shift", json={"all": "x"})
    assert res.status_code == 422
    res = client.post(f"/api/musicvideo/{created['project']}/lyric-shift", json={"all": -0.3, "rerender": False})
    assert res.status_code == 200, res.text
    assert res.json()["lyric_shift"] == {"all": -0.3, "lines": {}}


# ---------------------------------------------------------------- fixes: new audio (voice swap)

def _second_song(src: Path, dest: Path, seconds: float) -> Path:
    shutil.copytree(src, dest)
    (dest / "master.wav").unlink()
    subprocess.run([shutil.which("ffmpeg"), "-y", "-v", "error", "-f", "lavfi", "-i",
                    f"anullsrc=r=44100:cl=stereo:d={seconds}", str(dest / "master.wav")], check=True)
    return dest


def _peak_db(path: Path) -> float:
    out = subprocess.run([shutil.which("ffmpeg"), "-v", "info", "-i", str(path), "-map", "0:a:0", "-af", "volumedetect",
                          "-f", "null", "-"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stderr
    value = out.split("max_volume:")[1].split("dB")[0].strip()
    return -200.0 if value == "-inf" else float(value)


async def test_new_audio_replaces_only_the_sound_of_a_finished_clip(runtime, monkeypatch, song_dir, fake_image_provider,
                                                                     tmp_path):
    service, _ = _service(runtime, monkeypatch)
    published = []
    monkeypatch.setattr(runtime.publisher, "publish_clip",
                        lambda name, **kw: published.append(name) or {"folder": str(tmp_path / "pub")})
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS})
    with pytest.raises(ValidationFailed):  # not finished yet
        await service.replace_audio(created["project"], str(song_dir))
    done = await service.confirm(created["project"], wait=True)
    video = Path(done["outputs"]["video"])
    subprocess.run([shutil.which("ffmpeg"), "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=green:s=320x180:r=30:d=30",
                    "-i", str(song_dir / "master.wav"), "-shortest", "-c:v", "libx264", "-c:a", "aac", str(video)], check=True)
    assert _peak_db(video) > -30  # the click track is loud
    bought = len(fake_image_provider.submitted)

    with pytest.raises(ValidationFailed):  # a song of another length does not fit the clip
        await service.replace_audio(created["project"], str(_second_song(song_dir, tmp_path / "short", 20)))
    swapped = await service.replace_audio(created["project"], str(_second_song(song_dir, tmp_path / "quiet", 30)))
    assert _peak_db(video) < -80  # the new (silent) voice is in
    assert swapped["song"]["folder"] == str((tmp_path / "quiet").resolve())
    assert swapped["sections"] == done["sections"]  # the analysis (and every picture) is kept
    assert len(fake_image_provider.submitted) == bought
    job = swapped["publish_job"]  # the folder is redone in the background: the call returns in seconds
    for _ in range(100):
        if runtime.publisher.job(job["id"])["status"] != "running":
            break
        await asyncio.sleep(0.05)
    assert runtime.publisher.job(job["id"])["status"] == "done"
    assert published == [created["project"], created["project"]]  # after the clip, and again with the new voice


def test_api_new_audio_needs_a_song_folder(client, runtime, monkeypatch, song_dir):
    import asyncio

    service, _ = _service(runtime, monkeypatch)
    created = asyncio.run(service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS}))
    assert client.post(f"/api/musicvideo/{created['project']}/audio", json={}).status_code == 422
    res = client.post(f"/api/musicvideo/{created['project']}/audio", json={"song_dir": str(song_dir)})
    assert res.status_code == 400 and "готов клип" in res.text


def test_cli_fixes_shift_audio_and_publish_video(runtime, monkeypatch, song_dir, capsys):
    import asyncio

    from app import cli

    monkeypatch.setattr(cli, "build_runtime", lambda **kw: runtime)
    service, _ = _service(runtime, monkeypatch)
    created = asyncio.run(service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS}))
    key = f"{created['sections'][1]['id']}:0"
    assert cli.main(["musicvideo", "shift", created["project"], "--all", "0.5", "--line", f"{key}=-0.25", "--no-render",
                     "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["lyric_shift"] == {"all": 0.5, "lines": {key: -0.25}}
    assert cli.main(["musicvideo", "audio", created["project"], "--song-dir", str(song_dir)]) == 2
    assert "готов клип" in capsys.readouterr().out
    assert cli.main(["musicvideo", "publish-video", "--video", str(song_dir / "none.mp4"), "--song-dir", str(song_dir),
                     "--source", "visualizer"]) == 2


# ---------------------------------------------------------------- singers and singing modes

LIP = "fal-ai/kling-video/lipsync/audio-to-video"


def _with_vocals(runtime, service, song_dir):
    vocals = song_dir / "vocals.wav"
    shutil.copy(song_dir / "master.wav", vocals)
    meta = json.loads((song_dir / "song.json").read_text(encoding="utf-8"))
    meta["files"]["vocals"] = "vocals.wav"
    (song_dir / "song.json").write_text(json.dumps(meta), encoding="utf-8")
    runtime.secrets.set("fal", "test-key-not-real")
    service.lipsync_runner = FakeLipsync()
    service.recogniser = lambda path, language: []


def _singer(runtime, entity_id="mira"):
    runtime.consistency.save_character({"id": entity_id, "name": "Мира", "description": "30s, dark curls, red scarf",
                                        "profile": {"singer": True, "voice": "female"}})


async def test_sing_mode_validation(runtime, monkeypatch, song_dir):
    service, _ = _service(runtime, monkeypatch)
    runtime.consistency.save_character({"id": "ivan", "name": "Иван"})
    for bad in ({"sing_mode": "loud"}, {"singer_id": "nobody"}, {"singer_id": "ivan"}):
        with pytest.raises(ValidationFailed):
            await service.create({"song_dir": str(song_dir), "mode": "stills", **OPTS, **bad})


async def test_story_mode_sings_nothing(runtime, monkeypatch, song_dir):
    service, _ = _service(runtime, monkeypatch)
    _with_vocals(runtime, service, song_dir)
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS,
                                    "lipsync_model": LIP, "sing_mode": "story"})
    assert not any(s["sing"] for s in created["shots"])
    assert not any(b["item"] == "lip-sync" for b in created["estimate"]["breakdown"])


async def test_singing_mode_sings_every_long_line(runtime, monkeypatch, song_dir):
    service, _ = _service(runtime, monkeypatch)
    _with_vocals(runtime, service, song_dir)
    base = {"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS, "lipsync_model": LIP, "lipsync_max": 1}
    mixed = await service.create({**base, "name": "a"})
    singing = await service.create({**base, "name": "b", "sing_mode": "singing"})
    assert sum(s["sing"] for s in mixed["shots"]) == 1
    assert sum(s["sing"] for s in singing["shots"]) > 1
    assert any("пеещ" in w for w in singing["warnings"])


async def test_singing_without_model_warns(runtime, monkeypatch, song_dir):
    service, _ = _service(runtime, monkeypatch)
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", **OPTS, "sing_mode": "singing"})
    assert not any(s["sing"] for s in created["shots"])
    assert any("модел" in w for w in created["warnings"])


async def test_sing_stills_use_the_singer(runtime, monkeypatch, song_dir, fake_image_provider):
    service, _ = _service(runtime, monkeypatch)
    _with_vocals(runtime, service, song_dir)
    _singer(runtime)
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS,
                                    "lipsync_model": LIP, "sing_mode": "singing", "singer_id": "mira"})
    done = await service.confirm(created["project"], wait=True)
    assert done["status"] == "done", done["error"]
    requests = fake_image_provider.submitted
    assert len(requests) == len(done["shots"])
    for shot, request in zip(done["shots"], requests):
        if shot["sing"]:
            assert request.character_id == "mira" and "clones" not in (request.negative_prompt or "")
            assert "red scarf" in request.prompt and "one of:" not in request.prompt
        else:
            assert request.character_id is None
    assert any(s["sing"] for s in done["shots"])


async def test_deleted_singer_falls_back(runtime, monkeypatch, song_dir, fake_image_provider):
    service, _ = _service(runtime, monkeypatch)
    _with_vocals(runtime, service, song_dir)
    _singer(runtime)
    created = await service.create({"song_dir": str(song_dir), "mode": "stills", "budget_usd": 5, **OPTS,
                                    "lipsync_model": LIP, "singer_id": "mira"})
    runtime.consistency.delete_character("mira")
    done = await service.confirm(created["project"], wait=True)
    assert done["status"] == "done", done["error"]
    assert all(r.character_id is None for r in fake_image_provider.submitted)


async def test_writer_brief_names_the_singer(analysis, tmp_path):
    from app.musicvideo.lipsync import mark_singing

    shots = mark_singing(plan_shots(analysis, "mixed"), analysis, max_count=2)
    llm = FakeLLM({"concept": "c", "look": "warm", "cast": [{"id": "ivan", "look": "40s, grey coat"}], "shots": []})
    singer = {"name": "Мира", "voice": "female", "look": "30s, dark curls, red scarf"}
    script = await write_script(llm, "m", package(tmp_path), analysis, shots, singer=singer)
    assert llm.calls[0]["song"]["singer"]["look"] == "30s, dark curls, red scarf"
    assert script["singer"] == singer
    sung = next(s for s in shots if s.sing)
    prompt = full_prompt(sung, script)
    assert "one of:" not in prompt and "grey coat" not in prompt
