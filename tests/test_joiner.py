"""Joining the person's own clips and photos into one video, and using their media as Montage shots."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.errors import AtelierError

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


class FakeFfmpeg:
    """Records every call; ffprobe answers with a duration and whether the file has sound."""

    def __init__(self, audio: set[str]) -> None:
        self.audio = audio
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[0] == "ffprobe":
            path = argv[-1]
            if "-show_streams" in argv:
                streams = [{"codec_type": "video"}] + ([{"codec_type": "audio"}] if Path(path).name in self.audio else [])
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"streams": streams}), stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"format": {"duration": "3.0"}}), stderr="")
        Path(argv[-1]).write_bytes(b"fake-mp4")  # the output file exists, as with real ffmpeg
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")


@pytest.fixture
def joiner(runtime, tmp_path):
    from app.ffmpeg_util import Ffmpeg
    from app.joiner import ClipJoiner

    def add(name, kind, data=b"x"):
        src = tmp_path / name
        src.write_bytes(data)
        return runtime.gallery.ingest_path(src, kind=kind, source="upload")

    fake = FakeFfmpeg(audio=set())
    j = ClipJoiner(runtime.paths, runtime.gallery, Ffmpeg(runner=fake))
    j.fake = fake
    j.add = add
    return j


def _segment_calls(fake):
    return [c for c in fake.calls if c[0] == "ffmpeg" and any(str(a).endswith(".seg.mp4") for a in c[-1:])]


def test_clips_and_photos_are_normalised_to_one_size_with_sound(joiner):
    clip = joiner.add("a.mp4", "video")
    photo = joiner.add("b.png", "image")
    joiner.fake.audio.add(Path(clip.path).name)
    asset = joiner.join([{"asset_id": clip.id}, {"asset_id": photo.id, "seconds": 5}], aspect="9:16")
    segments = _segment_calls(joiner.fake)
    assert len(segments) == 2
    video_cmd, image_cmd = (" ".join(c) for c in segments)
    assert "pad=1080:1920" in video_cmd and "0:a:0" in video_cmd  # whole frame kept, its own sound kept
    assert "zoompan" in image_cmd and "anullsrc" in image_cmd and "-t 5" in image_cmd  # silent still with motion
    final = " ".join(joiner.fake.calls[-1])
    assert "concat" in final
    assert asset.kind == "video" and "join" in asset.tags


def test_without_sound_every_clip_gets_silence(joiner):
    clip = joiner.add("a.mp4", "video")
    joiner.fake.audio.add(Path(clip.path).name)
    joiner.join([{"asset_id": clip.id}, {"asset_id": clip.id}], keep_audio=False)
    for cmd in _segment_calls(joiner.fake):
        assert "anullsrc" in " ".join(cmd) and "0:a:0" not in " ".join(cmd)


def test_fade_uses_crossfades_and_music_is_mixed_under(joiner):
    a = joiner.add("a.mp4", "video")
    b = joiner.add("b.mp4", "video")
    song = joiner.add("song.mp3", "audio")
    joiner.join([{"asset_id": a.id}, {"asset_id": b.id}], fade=0.5, music_asset_id=song.id, music_volume=0.2)
    cmds = [" ".join(c) for c in joiner.fake.calls if c[0] == "ffmpeg"]
    assert any("xfade=transition=fade:duration=0.5" in c and "acrossfade=d=0.5" in c for c in cmds)
    assert "amix" in cmds[-1] and "volume=0.2" in cmds[-1]


def test_bad_inputs_are_refused(joiner):
    song = joiner.add("song.mp3", "audio")
    with pytest.raises(AtelierError):
        joiner.join([])
    with pytest.raises(AtelierError):
        joiner.join([{"asset_id": song.id}])  # audio is music, not a clip
    with pytest.raises(AtelierError):
        joiner.join([{"asset_id": "nope"}])
    with pytest.raises(AtelierError):
        joiner.join([{"asset_id": song.id}], aspect="4:3")


@pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg")
def test_real_join_of_two_clips_and_a_photo(runtime, tmp_path):
    from app.ffmpeg_util import Ffmpeg
    from app.joiner import ClipJoiner

    def make(name, *args):
        out = tmp_path / name
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args, str(out)], check=True)
        return out

    with_sound = make("a.mp4", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1",
                      "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-shortest")
    silent = make("b.mp4", "-f", "lavfi", "-i", "testsrc2=size=240x320:rate=30:duration=1")
    photo = make("c.png", "-f", "lavfi", "-i", "testsrc=size=400x300", "-frames:v", "1")
    ids = [runtime.gallery.ingest_path(p, kind=k, source="upload").id
           for p, k in ((with_sound, "video"), (silent, "video"), (photo, "image"))]
    joiner = ClipJoiner(runtime.paths, runtime.gallery, Ffmpeg())
    asset = joiner.join([{"asset_id": ids[0]}, {"asset_id": ids[1]}, {"asset_id": ids[2], "seconds": 1}],
                        aspect="16:9", fade=0.25)
    probe = json.loads(subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format",
                                       "-show_streams", asset.path], capture_output=True, text=True).stdout)
    kinds = {s["codec_type"] for s in probe["streams"]}
    video = next(s for s in probe["streams"] if s["codec_type"] == "video")
    assert kinds == {"video", "audio"}
    assert (video["width"], video["height"]) == (1920, 1080)
    assert 2.3 <= float(probe["format"]["duration"]) <= 2.8  # 3 x 1 s minus two 0.25 s crossfades


# ---------- HTTP and CLI ----------


def test_join_over_http(montage_client, montage_runtime, tmp_path, monkeypatch):
    from app.ffmpeg_util import Ffmpeg

    fake = FakeFfmpeg(audio=set())
    monkeypatch.setattr(montage_runtime.joiner, "ffmpeg", Ffmpeg(runner=fake))
    src = tmp_path / "a.mp4"
    src.write_bytes(b"x")
    clip = montage_runtime.gallery.ingest_path(src, kind="video", source="upload")
    res = montage_client.post("/api/join", json={"items": [{"asset_id": clip.id}, {"asset_id": clip.id}],
                                                  "aspect": "16:9", "title": "My mix"})
    assert res.status_code == 200, res.text
    assert res.json()["asset"]["title"] == "My mix"
    assert montage_client.post("/api/join", json={"items": []}).status_code == 400


def test_cli_import_and_join(montage_runtime, monkeypatch, tmp_path, capsys):
    import app.cli as cli
    from app.ffmpeg_util import Ffmpeg

    monkeypatch.setattr(cli, "build_runtime", lambda *a, **k: montage_runtime)
    fake = FakeFfmpeg(audio=set())
    monkeypatch.setattr(montage_runtime.joiner, "ffmpeg", Ffmpeg(runner=fake))
    a, b = tmp_path / "one.mp4", tmp_path / "two.jpg"
    a.write_bytes(b"x")
    b.write_bytes(b"y")
    assert cli.main(["import", str(a), str(b), "--json"]) == 0
    imported = json.loads(capsys.readouterr().out)
    assert [i["kind"] for i in imported] == ["video", "image"]
    assert cli.main(["join", "--asset", imported[0]["id"], "--file", str(b), "--image-seconds", "3",
                     "--fade", "0.5", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "video"
    assert cli.main(["join"]) == 1  # nothing to join


def test_own_media_as_a_montage_shot(montage_client, montage_runtime, tmp_path):
    from app.beats import Beat

    store = montage_runtime.montage.store
    project = montage_runtime.montage.save_project({"name": "Mine", "script": "# Mine\n\n## One\n\nHello there."})
    name = project.name
    loaded = store.load(name)
    loaded.scenes[0].beats = [Beat(id="b1", text="Hello there.", start=0.0, end=2.0)]
    store.save(loaded)
    photo = tmp_path / "me.png"
    photo.write_bytes(b"png")
    asset = montage_runtime.gallery.ingest_path(photo, kind="image", source="upload")
    res = montage_client.put(f"/api/projects/{name}/beats/b1/media", json={"asset_id": asset.id})
    assert res.status_code == 200, res.text
    assert store.load(name).scenes[0].beats[0].asset_id == asset.id
    assert montage_client.put(f"/api/projects/{name}/beats/zz/media", json={"asset_id": asset.id}).status_code == 404
    assert montage_client.put(f"/api/projects/{name}/beats/b1/media", json={"asset_id": "nope"}).status_code == 404
    cleared = montage_client.put(f"/api/projects/{name}/beats/b1/media", json={"asset_id": None})
    assert cleared.status_code == 200 and store.load(name).scenes[0].beats[0].asset_id is None
