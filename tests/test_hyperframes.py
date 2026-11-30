"""HyperFrames cards: templates fill safely, render/overlay call the right commands, the CLI wires it up."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from app.errors import AtelierError, ValidationFailed
from app.hyperframes import TEMPLATES, HyperFrames, cli_prefix, fill_template, find_launcher
from app.paths import Paths


class FakeRunner:
    def __init__(self, returncode: int = 0, write_output: bool = True, stdout: str = "") -> None:
        self.calls: list[tuple[list[str], dict]] = []
        self.returncode = returncode
        self.write_output = write_output
        self.stdout = stdout

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if self.write_output:
            target = argv[argv.index("--output") + 1] if "--output" in argv else argv[-1]
            Path(target).write_bytes(b"fake-video")
        return subprocess.CompletedProcess(argv, self.returncode, stdout=self.stdout, stderr="boom")


@pytest.fixture
def hf(tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    runner = FakeRunner()
    return HyperFrames(Paths.from_env(tmp_path), runner=runner, launcher=Path("/skills/plugin-cli.mjs")), runner


def test_every_template_fills_without_leftovers():
    for t in TEMPLATES.values():
        out = fill_template(t, {}, duration=t.default_duration, width=1920, height=1080, image_rel="assets/plate.png")
        assert "{{" not in out
        assert 'data-duration="' in out
        assert "window.__timelines[\"main\"]" in out


def test_text_is_html_escaped_and_lines_become_rows():
    t = TEMPLATES["log-card"]
    out = fill_template(t, {"header": "<b>x</b>", "lines": "> one\n\n  two & three\n> LOGGED."},
                        duration=8, width=1920, height=1080, image_rel=None)
    assert "&lt;b&gt;x&lt;/b&gt;" in out and "<b>x</b>" not in out
    rows = re.findall(r'<div class="(ln(?: last)?)" id="ln-\d">', out)
    assert rows == ["ln", "ln", "ln last"]
    assert "two &amp; three" in out
    assert 'id="plate-img"' not in out  # no still → dark ground


def test_bad_inputs_are_rejected():
    t = TEMPLATES["title-card"]
    with pytest.raises(ValidationFailed):
        fill_template(t, {"nope": "x"}, duration=5, width=1920, height=1080, image_rel=None)
    with pytest.raises(ValidationFailed):
        fill_template(t, {}, duration=5, width=1920, height=1080, image_rel=None, accent="red;}")
    with pytest.raises(ValidationFailed):
        fill_template(TEMPLATES["log-card"], {"lines": "\n \n"}, duration=5, width=1920, height=1080, image_rel=None)


def test_build_project_copies_still_and_sets_size(hf, tmp_path):
    h, _ = hf
    still = tmp_path / "axiom.png"
    still.write_bytes(b"png")
    project = h.build_project("log-card", {"lines": "a\nb"}, image=still, aspect="9:16", duration=6)
    html = (project / "index.html").read_text(encoding="utf-8")
    assert (project / "assets" / "plate.png").read_bytes() == b"png"
    assert 'data-width="1080"' in html and 'data-height="1920"' in html and 'data-duration="6"' in html
    assert json.loads((project / "atelier.json").read_text(encoding="utf-8"))["template"] == "log-card"
    with pytest.raises(ValidationFailed):
        h.build_project("nope", {})
    with pytest.raises(ValidationFailed):
        h.build_project("log-card", {}, duration=500)


def test_render_runs_launcher_in_project_dir(hf, tmp_path):
    h, runner = hf
    project = h.build_project("lower-third", {"name": "WREN"})
    out = tmp_path / "o" / "lt.webm"
    h.render(project, out, transparent=True, variables={"a": 1})
    argv, kwargs = runner.calls[-1]
    assert argv[:3] == ["node", str(Path("/skills/plugin-cli.mjs")), "render"]
    assert argv[argv.index("--format") + 1] == "webm"
    assert json.loads(argv[argv.index("--variables") + 1]) == {"a": 1}
    assert kwargs["cwd"] == str(project.resolve())
    assert out.read_bytes() == b"fake-video"


def test_render_failure_is_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    h = HyperFrames(Paths.from_env(tmp_path), runner=FakeRunner(returncode=1, write_output=False), launcher=None)
    project = h.build_project("title-card", {"title": "Ep 1"})
    with pytest.raises(AtelierError, match="exit 1"):
        h.render(project, tmp_path / "x.mp4")


def test_overlay_builds_ffmpeg_with_alpha_decoder(hf, tmp_path):
    h, runner = hf
    base, ov = tmp_path / "b.mp4", tmp_path / "o.webm"
    base.write_bytes(b"1")
    ov.write_bytes(b"2")
    h.overlay(base, ov, tmp_path / "out.mp4", at=2.5)
    argv, _ = runner.calls[-1]
    assert argv[0] == "ffmpeg"
    assert argv[argv.index("-c:v") + 1] == "libvpx-vp9"  # decoder before the overlay input keeps alpha
    assert "+2.500/TB" in argv[argv.index("-filter_complex") + 1]
    with pytest.raises(ValidationFailed):
        h.overlay(base, ov, tmp_path / "out.mp4", at=-1)


def test_launcher_discovery(tmp_path, monkeypatch):
    monkeypatch.delenv("ATELIER_HYPERFRAMES_CLI", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    launcher = tmp_path / ".agents" / "skills" / "hyperframes" / "scripts" / "plugin-cli.mjs"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("//")
    deep = tmp_path / "a" / "b" / "c.py"
    assert find_launcher(deep) == launcher
    assert find_launcher(tmp_path.parent / "elsewhere.py") is None
    assert cli_prefix(None)[:2] == ["npx", "--yes"]


def test_cli_hf_card_no_render(tmp_path, monkeypatch, capsys):
    from app.cli import main

    monkeypatch.setenv("ATELIER_DATA_DIR", str(tmp_path / "data"))
    rc = main(["hf-card", "--template", "log-card", "--set", "lines=> A\\n> B", "--no-render", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    html = (Path(payload["project"]) / "index.html").read_text(encoding="utf-8")
    assert "&gt; A" in html and "&gt; B" in html
    assert main(["hf-templates"]) == 0
