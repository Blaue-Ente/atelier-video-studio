"""HyperFrames (HTML → MP4) as a render step for animated titles, log cards and overlays.

HyperFrames renders a deterministic HTML/GSAP composition frame by frame in headless Chrome
(https://github.com/heygen-com/hyperframes, Apache-2.0). Atelier ships a few templates under
``app/hyperframes_templates/``; :class:`HyperFrames` fills one in, renders it with the HyperFrames
CLI and can lay a transparent overlay onto an existing clip with ffmpeg.

Rendering is slow (roughly 25–30 s of wall time per second of 1080p video on a laptop), so it is
meant for short cards and overlays, not whole episodes.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.errors import AtelierError, ValidationFailed
from app.paths import Paths

TEMPLATES_DIR = Path(__file__).resolve().parent / "hyperframes_templates"
PINNED_CLI = "hyperframes@0.10.2"
LAUNCHER_REL = Path(".agents") / "skills" / "hyperframes" / "scripts" / "plugin-cli.mjs"
RESOLUTIONS = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080)}

Runner = Callable[..., subprocess.CompletedProcess]


@dataclass(frozen=True)
class Template:
    name: str
    description: str
    fields: dict[str, str]
    default_duration: float
    uses_image: bool
    transparent: bool = False
    defaults: dict[str, str] = field(default_factory=dict)


TEMPLATES: dict[str, Template] = {
    "log-card": Template(
        name="log-card",
        description="Terminal log typing line by line over a slowly pushed-in still (scanlines, grain).",
        fields={"header": "Panel header", "tag": "Right-hand header tag", "lines": "Log lines, one per line (the last is bold)"},
        default_duration=10.0,
        uses_image=True,
        defaults={"header": "AXIOM v1.0 // HOUSEHOLD UNIT", "tag": "LOG 0113", "lines": "> PROPOSAL #113\n> STATUS: LOGGED."},
    ),
    "title-card": Template(
        name="title-card",
        description="Episode title: kicker, big title, accent rule and subtitle over a still or a dark ground.",
        fields={"kicker": "Small line above the title", "title": "Title", "subtitle": "Line under the title"},
        default_duration=5.0,
        uses_image=True,
        defaults={"kicker": "BEFORE THE SHUTDOWN", "title": "Episode 1", "subtitle": ""},
    ),
    "lower-third": Template(
        name="lower-third",
        description="Name and role bar, rendered with transparency to lay over a clip (hf-overlay).",
        fields={"name": "Name", "role": "Role or caption"},
        default_duration=4.0,
        uses_image=False,
        transparent=True,
        defaults={"name": "AXIOM", "role": "household unit v1.0"},
    ),
}


def find_launcher(start: Path | None = None) -> Path | None:
    """The installed HyperFrames skill launcher: $ATELIER_HYPERFRAMES_CLI, then .agents/skills above us, then ~."""
    env = os.environ.get("ATELIER_HYPERFRAMES_CLI")
    if env and Path(env).is_file():
        return Path(env)
    here = (start or Path(__file__)).resolve()
    for parent in [here, *here.parents]:
        candidate = parent / LAUNCHER_REL
        if candidate.is_file():
            return candidate
    home = Path.home() / LAUNCHER_REL
    return home if home.is_file() else None


def cli_prefix(launcher: Path | None) -> list[str]:
    if launcher is not None:
        return ["node", str(launcher)]
    return ["npx", "--yes", PINNED_CLI]


def _esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _log_lines_html(text: str) -> str:
    lines = [ln.rstrip() for ln in str(text or "").replace("\r\n", "\n").split("\n") if ln.strip()]
    if not lines:
        raise ValidationFailed("log-card needs at least one line of text.")
    if len(lines) > 9:
        raise ValidationFailed("log-card fits at most 9 lines.")
    rows = []
    for i, ln in enumerate(lines):
        cls = "ln last" if i == len(lines) - 1 and len(lines) > 1 else "ln"
        rows.append(f'          <div class="{cls}" id="ln-{i}"><span>{_esc(ln)}</span></div>')
    return "\n".join(rows)


def fill_template(
    template: Template,
    values: dict[str, Any],
    *,
    duration: float,
    width: int,
    height: int,
    image_rel: str | None,
    accent: str = "#ffb347",
    focus: tuple[float, float] = (50.0, 30.0),
) -> str:
    """Return the template's index.html with every {{PLACEHOLDER}} filled (text HTML-escaped)."""
    source = (TEMPLATES_DIR / template.name / "index.html").read_text(encoding="utf-8")
    if not re.fullmatch(r"#[0-9a-fA-F]{3,8}", accent or ""):
        raise ValidationFailed("accent must be a hex colour such as #ffb347.")
    merged = {**template.defaults, **{k: v for k, v in values.items() if v is not None}}
    unknown = set(values) - set(template.fields)
    if unknown:
        raise ValidationFailed(f"{template.name} has no field(s): {', '.join(sorted(unknown))}. "
                               f"Fields: {', '.join(template.fields)}")
    subs: dict[str, str] = {
        "DURATION": f"{float(duration):g}",
        "WIDTH": str(int(width)),
        "HEIGHT": str(int(height)),
        "ACCENT": accent,
        "FOCUS_X": f"{float(focus[0]):g}",
        "FOCUS_Y": f"{float(focus[1]):g}",
        "PLATE_IMG": f'<img id="plate-img" src="{_esc(image_rel)}" alt="" />' if image_rel else "",
    }
    for key in template.fields:
        if key == "lines":
            subs["LINES"] = _log_lines_html(merged.get("lines", ""))
        else:
            subs[key.upper()] = _esc(merged.get(key, ""))
    filled = re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: subs.get(m.group(1), m.group(0)), source)
    leftover = re.findall(r"\{\{[A-Z_]+\}\}", filled)
    if leftover:
        raise AtelierError(f"Template {template.name} has unfilled placeholders: {', '.join(sorted(set(leftover)))}")
    return filled


class HyperFrames:
    def __init__(self, paths: Paths, *, runner: Runner | None = None, launcher: Path | None = None) -> None:
        self.paths = paths
        self._runner = runner or subprocess.run
        self._launcher = launcher if launcher is not None else find_launcher()

    # -- availability -----------------------------------------------------------------
    @property
    def work_dir(self) -> Path:
        return self.paths.data_dir / "hyperframes"

    def available(self) -> tuple[bool, str]:
        if shutil.which("node") is None and self._runner is subprocess.run:
            return False, "Node.js 22+ is not on PATH; HyperFrames needs it (and Chrome) to render."
        how = f"skill launcher {self._launcher}" if self._launcher else f"npx {PINNED_CLI}"
        return True, how

    # -- projects ---------------------------------------------------------------------
    def build_project(
        self,
        template_name: str,
        values: dict[str, Any],
        *,
        image: Path | None = None,
        duration: float | None = None,
        aspect: str = "16:9",
        accent: str = "#ffb347",
        focus: tuple[float, float] = (50.0, 30.0),
        name: str | None = None,
    ) -> Path:
        template = TEMPLATES.get(template_name)
        if template is None:
            raise ValidationFailed(f"Unknown HyperFrames template '{template_name}'. Have: {', '.join(TEMPLATES)}")
        if aspect not in RESOLUTIONS:
            raise ValidationFailed(f"aspect must be one of {', '.join(RESOLUTIONS)}")
        dur = float(duration or template.default_duration)
        if not 1.0 <= dur <= 60.0:
            raise ValidationFailed("duration must be between 1 and 60 seconds.")
        width, height = RESOLUTIONS[aspect]
        slug = re.sub(r"[^a-z0-9-]+", "-", (name or template_name).lower()).strip("-") or template_name
        project = self.work_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}"
        (project / "assets").mkdir(parents=True, exist_ok=True)
        image_rel = None
        if image is not None and template.uses_image:
            if not Path(image).is_file():
                raise ValidationFailed(f"Image not found: {image}")
            image_rel = f"assets/plate{Path(image).suffix.lower() or '.png'}"
            shutil.copyfile(image, project / image_rel)
        html_text = fill_template(template, values, duration=dur, width=width, height=height,
                                  image_rel=image_rel, accent=accent, focus=focus)
        (project / "index.html").write_text(html_text, encoding="utf-8")
        (project / "hyperframes.json").write_text(json.dumps({
            "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
            "paths": {"blocks": "compositions", "components": "compositions/components", "assets": "assets"},
            "media": {"autoProxy": True},
            "authoringSkill": "hyperframes",
        }, indent=2), encoding="utf-8")
        (project / "atelier.json").write_text(json.dumps({
            "template": template_name, "values": values, "duration": dur, "aspect": aspect,
            "accent": accent, "transparent": template.transparent,
        }, indent=2, ensure_ascii=False), encoding="utf-8")
        return project

    # -- rendering --------------------------------------------------------------------
    def render(
        self,
        project: Path,
        out: Path,
        *,
        transparent: bool = False,
        quality: str = "looks",
        variables: dict[str, Any] | None = None,
        timeout: float = 3600,
    ) -> Path:
        project = Path(project).resolve()
        if not (project / "index.html").is_file():
            raise ValidationFailed(f"No index.html in {project}")
        out = Path(out).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        argv = [*cli_prefix(self._launcher), "render", "--output", str(out), "--quality", quality, "--quiet"]
        if transparent:
            argv += ["--format", "webm"]
        if variables:
            argv += ["--variables", json.dumps(variables, ensure_ascii=False)]
        try:
            proc = self._runner(argv, cwd=str(project), capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=timeout)
        except FileNotFoundError as exc:
            raise AtelierError("HyperFrames needs Node.js 22+ on PATH (and Chrome).") from exc
        except subprocess.TimeoutExpired as exc:
            raise AtelierError(f"HyperFrames render took longer than {int(timeout)} s.") from exc
        if proc.returncode != 0 or not out.is_file():
            tail = "\n".join((proc.stderr or proc.stdout or "").strip().splitlines()[-12:])
            raise AtelierError(f"HyperFrames render failed (exit {proc.returncode}).\n{tail}")
        return out

    def check(self, project: Path) -> dict[str, Any]:
        argv = [*cli_prefix(self._launcher), "check", "--json"]
        proc = self._runner(argv, cwd=str(Path(project).resolve()), capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=900)
        text = proc.stdout or ""
        start = text.find("{")
        try:
            return json.loads(text[start:]) if start >= 0 else {"ok": False, "raw": text[-2000:]}
        except json.JSONDecodeError:
            return {"ok": False, "raw": text[-2000:]}

    # -- compositing ------------------------------------------------------------------
    def overlay(self, base: Path, overlay: Path, out: Path, *, at: float = 0.0) -> Path:
        """Lay a transparent overlay over a clip, starting at `at` seconds: a WebM (HyperFrames)
        or a ProRes 4444 .mov (Vork)."""
        base, overlay, out = Path(base), Path(overlay), Path(out)
        for p in (base, overlay):
            if not p.is_file():
                raise ValidationFailed(f"File not found: {p}")
        if at < 0:
            raise ValidationFailed("at must be >= 0")
        out.parent.mkdir(parents=True, exist_ok=True)
        fc = (f"[1:v]setpts=PTS-STARTPTS+{at:.3f}/TB[o];"
              f"[o][0:v]scale2ref=w=iw:h=ih[o2][b];[b][o2]overlay=0:0:eof_action=pass:format=auto[v]")
        # libvpx keeps the alpha of a VP9 WebM; ProRes 4444 carries it natively.
        decoder = ["-c:v", "libvpx-vp9"] if overlay.suffix.lower() == ".webm" else []
        argv = ["ffmpeg", "-v", "error", "-y", "-i", str(base), *decoder, "-i", str(overlay),
                "-filter_complex", fc, "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-crf", "18",
                "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(out)]
        proc = self._runner(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
        if proc.returncode != 0 or not out.is_file():
            raise AtelierError(f"ffmpeg overlay failed: {(proc.stderr or '').strip()[-600:]}")
        return out
