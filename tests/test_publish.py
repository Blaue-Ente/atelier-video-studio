"""Publish folders: Videos\\Atelier\\<project>\\Епизод NN - <title>\\ with video, vertical, thumbnail, texts, srt, sources."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.errors import ValidationFailed
from app.projects import SceneState
from app.publish import SHORT_MAX, chapters, safe_name, short_windows, srt_from_lines, stamp, tags_for

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def test_chapters_follow_youtube_rules():
    items = [(0.0, "Начало"), (4.0, "Кратко"), (30.0, "Средата"), (70.0, "Краят"), (115.0, "Твърде късно")]
    marks = chapters(items, 120.0)
    assert marks[0] == (0.0, "Начало")
    assert [m[1] for m in marks] == ["Начало", "Средата", "Краят"]  # <10 s parts join, the last 5 s one drops
    assert chapters([(0, "a"), (30, "b")], 60) == []  # fewer than 3 -> none


def test_small_helpers():
    assert stamp(75) == "1:15" and stamp(3725) == "1:02:05"
    assert safe_name('Епизод: "Нощ"/1?') == "Епизод Нощ 1"
    srt = srt_from_lines([(0.0, 1.5, "Първи ред"), (61.25, 63.0, "Втори")])
    assert "1\n00:00:00,000 --> 00:00:01,500\nПърви ред" in srt and "00:01:01,250 --> 00:01:03,000" in srt
    assert tags_for("Кръчмата на Цеко", extra=["музикален клип"])[:2] == ["музикален клип", "кръчмата"]


def test_short_windows_take_the_chorus_first_then_other_parts():
    sections = [{"kind": "intro", "tag": "Intro", "start": 0, "end": 12},
                {"kind": "verse", "tag": "Verse", "start": 12, "end": 40},
                {"kind": "chorus", "tag": "Chorus", "start": 40, "end": 60},
                {"kind": "verse", "tag": "Verse", "start": 60, "end": 88},
                {"kind": "chorus", "tag": "Chorus", "start": 88, "end": 108},
                {"kind": "bridge", "tag": "Bridge", "start": 108, "end": 130},
                {"kind": "chorus", "tag": "Chorus", "start": 130, "end": 150}]
    parts = short_windows(sections, 150)
    assert [p["label"] for p in parts] == ["Припев", "Бридж", "Куплет"]
    assert parts[0]["start"] == 39.7
    for p in parts:
        assert 12 <= p["end"] - p["start"] <= SHORT_MAX
    for a in parts:
        for b in parts:
            assert a is b or a["end"] <= b["start"] + 1 or b["end"] <= a["start"] + 1


def test_short_windows_late_chorus_takes_in_the_build_up_and_no_sections_cut_evenly():
    late = short_windows([{"kind": "verse", "start": 0, "end": 20}, {"kind": "chorus", "start": 20, "end": 30}], 30)
    assert late[0]["label"] == "Припев" and late[0]["start"] == 0 and late[0]["end"] == 30
    even = short_windows([], 120)
    assert len(even) == 3 and all(p["end"] - p["start"] == 30 for p in even)
    assert short_windows([], 8) == []


def _tiny_video(path: Path, seconds: int = 12, size: str = "640x360") -> Path:
    subprocess.run([shutil.which("ffmpeg"), "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=24:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}", "-shortest", "-pix_fmt", "yuv420p",
                    str(path)], check=True)
    return path


@pytest.fixture
def publish_root(runtime, tmp_path):
    root = tmp_path / "Videos" / "Atelier"
    runtime.settings.update({"publish_dir": str(root)})
    return root


@needs_ffmpeg
def test_episode_folder_has_everything_for_an_upload(runtime, publish_root, tmp_path):
    montage = runtime.montage
    project = montage.save_project({"name": "night-shift", "aspect": "16:9"})
    project = montage.store.load(project.name)
    project.scenes = [SceneState(id=f"s{i}", title=f"Сцена {i}", text=f"Ред {i}. Още един ред.", duration=d)
                      for i, d in enumerate([12.0, 15.0, 13.0], 1)]
    project.last_render_path = str(_tiny_video(tmp_path / "final.mp4", 40))
    project.extra = {"youtube_title": "Нощна смяна", "youtube_description": "Охранител чува стъпки."}
    montage.store.save(project)

    manifest = runtime.publisher.publish("night-shift")
    folder = Path(manifest["folder"])
    assert folder == publish_root / "Нощна смяна" / "Епизод 01 - Нощна смяна"
    names = {p.name for p in folder.iterdir()}
    assert {"Нощна смяна 16x9.mp4", "Нощна смяна 9x16.mp4", "миниатюра.jpg", "публикуване.txt",
            "източници и лицензи.txt", "Нощна смяна.srt", "publish.json"} <= names
    ff = runtime.ffmpeg
    probe = subprocess.run([ff.probe_binary, "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height", "-of", "csv=p=0", str(folder / "миниатюра.jpg")],
                           capture_output=True, text=True).stdout.strip()
    assert probe == "1280,720"
    vertical = subprocess.run([ff.probe_binary, "-v", "error", "-select_streams", "v:0", "-show_entries",
                               "stream=width,height", "-of", "csv=p=0", str(folder / "Нощна смяна 9x16.mp4")],
                              capture_output=True, text=True).stdout.strip()
    assert vertical == "1080,1920"
    text = (folder / "публикуване.txt").read_text(encoding="utf-8")
    assert "Нощна смяна" in text and "Охранител чува стъпки." in text
    assert "0:00 Сцена 1" in text and "0:12 Сцена 2" in text and "0:27 Сцена 3" in text
    assert "синтетично" in text
    sources = (folder / "източници и лицензи.txt").read_text(encoding="utf-8")
    assert "Apache-2.0" in sources and "CC0" in sources
    assert "Ред 1." in (folder / "Нощна смяна.srt").read_text(encoding="utf-8")
    assert montage.store.load("night-shift").extra["publish_folder"] == str(folder)


def test_episode_without_a_final_render_is_refused(runtime, publish_root):
    runtime.montage.save_project({"name": "draft"})
    with pytest.raises(ValidationFailed):
        runtime.publisher.publish("draft")


def test_series_episode_goes_under_the_series_title(runtime, publish_root):
    series = runtime.series.create({"title": "Кръчмата", "idea": "Село край Дунава", "format_id": "micro-series"},
                                   default_model="m")
    runtime.montage.save_project({"name": f"{series.slug}-e03"})
    info = runtime.publisher.episode_info(runtime.montage.store.load(f"{series.slug}-e03"))
    assert info["folder"].parent == publish_root / "Кръчмата"
    assert info["folder"].name.startswith("Епизод 03 - ")


@needs_ffmpeg
def test_clip_folder_and_auto_publish_endpoint(runtime, publish_root, tmp_path, client):
    service = runtime.musicvideo
    video = _tiny_video(tmp_path / "clip.mp4", 30)
    song = tmp_path / "song.wav"
    subprocess.run([shutil.which("ffmpeg"), "-y", "-v", "error", "-f", "lavfi", "-i", "sine=duration=30", str(song)],
                   check=True)
    data = {
        "name": "кръчмата-20261126-051729", "title": "Кръчмата на Цеко", "status": "done", "stage": "готово",
        "options": {"mode": "mixed", "mode_used": "mixed", "aspect": "16:9", "writer_model": "m",
                    "video_model": "v", "video_provider": "fal"},
        "song": {"audio": str(song), "genre": "folk", "prompt": "balkan tavern"},
        "analysis": {"duration": 30.0, "sections": [
            {"id": "a", "tag": "Intro", "kind": "intro", "start": 0, "end": 10, "lines": []},
            {"id": "b", "tag": "Verse", "kind": "verse", "start": 10, "end": 20,
             "lines": [{"text": "Ой, ракийо", "start": 11, "end": 13}]},
            {"id": "c", "tag": "Chorus", "kind": "chorus", "start": 20, "end": 30, "lines": []}]},
        "shots": [], "script": {"concept": "Нощ в кръчмата."}, "outputs": {"video": str(video)}, "warnings": [],
        "lyric_shift": {"all": 1.0, "lines": {}},  # the user moved the text: subtitles follow
    }
    service.save(data)
    res = client.post(f"/api/musicvideo/{data['name']}/publish")
    assert res.status_code == 200, res.text
    folder = Path(res.json()["folder"])
    assert folder.parent == publish_root / "Кръчмата на Цеко"  # Публикуване\<song>\<clip>
    names = {p.name for p in folder.iterdir()}
    assert {"Кръчмата на Цеко 16x9.mp4", "Кръчмата на Цеко 9x16.mp4", "миниатюра.jpg", "публикуване.txt",
            "Кръчмата на Цеко.srt", "музика", "източници и лицензи.txt"} <= names
    assert "00:00:12,000 --> 00:00:14,000" in (folder / "Кръчмата на Цеко.srt").read_text(encoding="utf-8")
    text = (folder / "публикуване.txt").read_text(encoding="utf-8")
    assert "0:00 Интро" in text and "0:10 Куплет" in text and "0:20 Припев" in text and "Ой, ракийо" in text
    assert service.load(data["name"])["outputs"]["publish_folder"] == str(folder)
    assert service.load(data["name"])["analysis"]["sections"][1]["lines"][0]["start"] == 11  # stored as heard
    manifest = json.loads((folder / "publish.json").read_text(encoding="utf-8"))
    assert manifest["kind"] == "clip" and not manifest.get("warnings")
    shorts = sorted(p.name for p in (folder / "Shorts").glob("*.mp4"))
    assert shorts and shorts[0].startswith("Кръчмата на Цеко Short 1 - Припев")
    assert "#shorts" in (folder / "Shorts" / "shorts.txt").read_text(encoding="utf-8")
    tiktok = folder / "TikTok" / "Кръчмата на Цеко TikTok.mp4"
    assert tiktok.is_file() and "НАДПИС" in (folder / "TikTok" / "tiktok.txt").read_text(encoding="utf-8")
    probe = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height", "-of", "csv=p=0", str(tiktok)], capture_output=True, text=True)
    assert probe.stdout.strip() == "1080,1920"


def test_cli_publish_reports_unrendered_projects(runtime, publish_root, capsys, monkeypatch):
    from app import cli

    monkeypatch.setattr(cli, "build_runtime", lambda **kw: runtime)
    runtime.montage.save_project({"name": "draft"})
    code = cli.main(["publish", "draft"])
    assert code == 1 and "skip   draft" in capsys.readouterr().out
    assert cli.main(["publish"]) == 2
