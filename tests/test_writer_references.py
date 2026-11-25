"""Style references: videos and links turned into text, condensed into style notes the writers follow."""

from __future__ import annotations

import json
import subprocess

import pytest

from tests.test_writers import FakeWriterLLM, _new_series

STYLE = {"summary": "Cold open on a mystery, short punchy lines.", "hook": "a question in the first line",
         "structure": "three beats and a cliffhanger", "pacing": "160 words per minute",
         "voice": "intimate second person", "visuals": "dark blue night shots", "do": ["end on a question"],
         "dont": ["long intros"]}


def _ffmpeg_runner(argv):
    if argv[0] == "ffprobe":
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"format": {"duration": "60.0"}}), stderr="")
    if "showinfo" in " ".join(argv):
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="pts_time:10.0 x pts_time:20.0 y pts_time:40.5")
    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")


@pytest.fixture
def mrt(montage_runtime):
    from app.ffmpeg_util import Ffmpeg
    from app.writers.references import ReferenceAnalyzer

    fake = FakeWriterLLM()
    seen: dict[str, list[str]] = {"fetched": [], "transcribed": []}

    async def chat(*, system, user, model, images=None):
        if system.startswith("[stage:style]"):
            fake.calls.append(("style", user))
            fake.systems.append(system)
            return json.dumps(STYLE)
        return await fake(system=system, user=user, model=model, images=images)

    def fetcher(url):
        seen["fetched"].append(url)
        return {"title": "Ep 1 - The Signal", "channel": "Grace", "duration": 120, "description": "AI drama",
                "transcript": "Who called at three? " + "word " * 300}

    def transcriber(path):
        seen["transcribed"].append(path.name)
        return "The keeper waited. " + "night " * 148

    montage_runtime.montage.llm.chat_fn = chat
    montage_runtime.writers.fake = fake
    montage_runtime.writers.analyzer = ReferenceAnalyzer(Ffmpeg(runner=_ffmpeg_runner), fetcher=fetcher,
                                                         transcriber=transcriber)
    montage_runtime.seen = seen
    return montage_runtime


def test_metrics_give_pace_shots_and_hook():
    from app.writers.references import reference_metrics

    m = reference_metrics("w " * 150, 60.0, [10.0, 20.0, 40.0])
    assert m["words_per_minute"] == 150 and m["shots"] == 4 and m["avg_shot_seconds"] == 15.0
    assert len(m["hook"].split()) == 45
    assert reference_metrics("", 0, [])["words_per_minute"] is None


def test_vtt_captions_become_plain_text_without_repeats():
    from app.writers.references import _vtt_text

    vtt = "WEBVTT\nKind: captions\n\n00:00.000 --> 00:01.000\nHello <c>there</c>\n\n00:01.000 --> 00:02.000\nHello there\nfriend\n"
    assert _vtt_text(vtt) == "Hello there friend"


def test_channel_links_point_at_the_uploads():
    from app.writers.references import channel_videos_url

    assert channel_videos_url("https://www.youtube.com/@gracestudios.x") == "https://www.youtube.com/@gracestudios.x/videos"
    assert channel_videos_url("https://youtube.com/@a/") == "https://youtube.com/@a/videos"
    assert channel_videos_url("https://www.youtube.com/channel/UC123") == "https://www.youtube.com/channel/UC123/videos"
    assert channel_videos_url("https://www.youtube.com/@a/shorts") == "https://www.youtube.com/@a/shorts"
    assert channel_videos_url("https://www.youtube.com/watch?v=abc") == "https://www.youtube.com/watch?v=abc"
    assert channel_videos_url("https://youtu.be/abc") == "https://youtu.be/abc"


def test_dropped_videos_and_links_are_listed(mrt, tmp_path):
    refs = mrt.writers.references
    slug = _new_series(mrt.writers)
    folder = refs.folder(slug)
    (folder / "liked.mp4").write_bytes(b"video")
    (folder / "notes.txt").write_text("not a video")
    items = refs.scan(slug)
    assert [(i.kind, i.source) for i in items] == [("video", "liked.mp4")]
    link = refs.add(slug, "https://www.youtube.com/@gracestudios.x", notes="the cliffhangers")
    outside = tmp_path / "other.mov"
    outside.write_bytes(b"v")
    copied = refs.add(slug, str(outside))
    assert (folder / "other.mov").is_file() and copied.kind == "video"
    (folder / "liked.mp4").unlink()
    ids = {i.source for i in refs.scan(slug)}
    assert ids == {"https://www.youtube.com/@gracestudios.x", "other.mov"}
    refs.remove(slug, link.id)
    assert {i.kind for i in refs.items(slug)} == {"video"}
    with pytest.raises(Exception):
        refs.add(slug, str(tmp_path / "missing.mp4"))


async def test_analysis_writes_text_metrics_frames_and_style(mrt):
    refs = mrt.writers.references
    slug = _new_series(mrt.writers, episode_count=1)
    (refs.folder(slug) / "liked.mp4").write_bytes(b"video")
    refs.add(slug, "https://youtu.be/abc", notes="love the cold open")

    await mrt.writers.run(slug, "references")

    items = {i.kind: i for i in refs.items(slug)}
    video = refs.analysis(slug, items["video"].id)
    assert video["metrics"]["words_per_minute"] == 151 and video["metrics"]["shots"] == 4
    assert len(video["frames"]) == 6
    link = refs.analysis(slug, items["link"].id)
    assert link["title"] == "Ep 1 - The Signal" and "Who called at three?" in link["transcript"]
    style_call = next(u for stage, u in mrt.writers.fake.calls if stage == "style")
    assert "love the cold open" in style_call and "Who called at three?" in style_call
    assert refs.style(slug).hook == STYLE["hook"]

    # Already analysed references are not fetched or transcribed again.
    await mrt.writers.run(slug, "references")
    assert len(mrt.seen["fetched"]) == 1 and len(mrt.seen["transcribed"]) == 1


async def test_style_notes_reach_every_writing_prompt(mrt):
    slug = _new_series(mrt.writers, episode_count=1)
    mrt.writers.references.add(slug, "https://youtu.be/abc")
    await mrt.writers.run(slug, "all")  # "all" studies the references first
    stages = [stage for stage, _ in mrt.writers.fake.calls]
    assert stages[0] == "style"
    for system in mrt.writers.fake.systems[1:]:
        assert "Style references" in system and STYLE["hook"] in system
    assert "Style references" not in mrt.writers.fake.systems[0]


async def test_a_link_without_tools_reports_what_to_install(mrt):
    from app.errors import ValidationFailed
    from app.ffmpeg_util import Ffmpeg
    from app.writers.references import ReferenceAnalyzer

    def no_ytdlp(url):
        raise ValidationFailed("За линкове е нужен пакетът yt-dlp: pip install yt-dlp")

    mrt.writers.analyzer = ReferenceAnalyzer(Ffmpeg(runner=_ffmpeg_runner), fetcher=no_ytdlp)
    slug = _new_series(mrt.writers, episode_count=1)
    mrt.writers.references.add(slug, "https://youtu.be/abc")
    with pytest.raises(ValidationFailed) as info:
        await mrt.writers.run(slug, "references")
    assert "yt-dlp" in info.value.message


def test_references_over_http(mrt, montage_client):
    slug = _new_series(mrt.writers, episode_count=1)
    res = montage_client.post(f"/api/series/{slug}/references", json={"source": "https://youtu.be/xyz",
                                                                        "notes": "pace"})
    assert res.status_code == 200, res.text
    body = montage_client.get(f"/api/series/{slug}/references").json()
    assert body["items"][0]["source"] == "https://youtu.be/xyz" and body["items"][0]["notes"] == "pace"
    assert body["folder"].endswith("references") and "yt_dlp" in body["tools"]
    item_id = body["items"][0]["id"]
    assert montage_client.put(f"/api/series/{slug}/references/{item_id}", json={"notes": "hook"}).status_code == 200
    assert montage_client.get(f"/api/series/{slug}/references").json()["items"][0]["notes"] == "hook"
    gen = montage_client.post(f"/api/series/{slug}/generate", json={"stage": "references"})
    assert gen.status_code == 200
    assert montage_client.delete(f"/api/series/{slug}/references/{item_id}").status_code == 200
    assert montage_client.delete(f"/api/series/{slug}/references/..%2F..%2Fbible").status_code == 404
    assert mrt.series.exists(slug)


def test_cli_refs(mrt, monkeypatch, capsys):
    import app.cli as cli

    monkeypatch.setattr(cli, "build_runtime", lambda *a, **k: mrt)
    slug = _new_series(mrt.writers, episode_count=1)
    assert cli.main(["series", "refs", slug, "--add", "https://youtu.be/q", "--notes", "the voice"]) == 0
    capsys.readouterr()
    assert cli.main(["series", "refs", slug, "--analyze", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["style"]["hook"] == STYLE["hook"] and data["items"][0]["analysis"]["title"]
