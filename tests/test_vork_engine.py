from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app import vork_engine
from app.errors import ValidationFailed
from app.vork_engine import Vork, build_scene, find_vork

FONTS = ("regular.ttf", "bold.ttf")


def test_vork_bin_env_wins(tmp_path, monkeypatch):
    exe = tmp_path / "custom" / "vork.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    monkeypatch.setenv("VORK_BIN", str(exe))
    assert find_vork() == exe


def test_finds_vork_in_the_kit_layout_above_the_checkout(tmp_path, monkeypatch):
    monkeypatch.delenv("VORK_BIN", raising=False)
    monkeypatch.setattr(vork_engine, "_EXE", "vork.exe")
    kit = tmp_path / "Videos"
    exe = kit / "Tools" / "vork" / "vork.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    checkout = kit / "Tools" / "Neuer Ordner" / "atelier-video-studio" / "app"
    checkout.mkdir(parents=True)
    assert find_vork(checkout / "vork_engine.py") == exe


def test_title_card_scene_has_the_text_and_animation():
    scene = build_scene("title-card", {"kicker": "Before", "title": "Епизод 1", "subtitle": "AXIOM"}, duration=4,
                        width=1920, height=1080, accent="#ffb347", fonts=FONTS, image="plate.png")
    names = [n["name"] for n in scene["nodes"]]
    assert names[:2] == ["plate", "shade"] and {"kicker", "title", "subtitle", "rule"} <= set(names)
    title = next(n for n in scene["nodes"] if n["name"] == "title")
    assert title["content"] == "Епизод 1" and title["font"] == "bold.ttf"
    assert scene["render"] == {"resolution": [1920, 1080], "fps": 30, "duration": 4, "background": "#0b0d10"}
    assert scene["animation"][0]["tracks"]


def test_lower_third_is_transparent_and_clipped_in_its_own_space():
    scene = build_scene("lower-third", {"name": "AXIOM", "role": "робот"}, duration=4, width=1080, height=1920,
                        accent="#ffb347", fonts=FONTS)
    assert scene["render"]["background"] == "transparent"
    reveal = next(n for n in scene["nodes"] if n["name"] == "reveal")
    bar = next(n for n in scene["nodes"] if n["name"] == "bar")
    assert reveal["translation"] == [-10, 0, 0] and bar["clip-path"] == "reveal"


def test_templates_without_a_vork_version_are_refused():
    with pytest.raises(ValidationFailed):
        build_scene("log-card", {}, duration=4, width=1920, height=1080, accent="#fff", fonts=FONTS)


def test_render_calls_the_binary_with_the_scene_and_output(tmp_path, monkeypatch):
    monkeypatch.setattr(vork_engine, "find_fonts", lambda: (tmp_path / "r.ttf", tmp_path / "b.ttf"))
    seen = {}

    def runner(argv, **kwargs):
        seen["argv"] = argv
        Path(argv[argv.index("--out") + 1]).write_bytes(b"mp4")
        return subprocess.CompletedProcess(argv, 0, "", "")

    vork = Vork(runner=runner, binary=tmp_path / "vork.exe")
    scene = vork.write_project(tmp_path / "card", "title-card", {"title": "T"}, duration=3, width=1920, height=1080,
                               accent="#ffb347")
    out = vork.render(scene, tmp_path / "card.mp4")
    assert out.read_bytes() == b"mp4"
    assert seen["argv"][:3] == [str(tmp_path / "vork.exe"), "render", str(scene.resolve())]


def test_without_vork_the_engine_is_not_available(monkeypatch):
    monkeypatch.setattr(vork_engine, "find_vork", lambda start=None: None)
    assert Vork().available()[0] is False


def test_hf_card_uses_vork_automatically_when_it_is_installed(tmp_path, monkeypatch, capsys):
    import json

    from app.cli import main

    exe = tmp_path / "vork.exe"
    exe.write_bytes(b"")
    monkeypatch.setenv("VORK_BIN", str(exe))
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(vork_engine, "find_fonts", lambda: (tmp_path / "r.ttf", tmp_path / "b.ttf"))
    assert main(["hf-card", "--template", "title-card", "--set", "title=Епизод 1", "--no-render", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["engine"] == "vork" and Path(payload["scene"]).is_file()


def test_hf_card_falls_back_to_hyperframes_without_vork(tmp_path, monkeypatch, capsys):
    import json

    from app.cli import main

    monkeypatch.setattr(vork_engine, "find_vork", lambda start=None: None)
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    assert main(["hf-card", "--template", "title-card", "--set", "title=Епизод 1", "--no-render", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "engine" not in payload and (Path(payload["project"]) / "index.html").is_file()
