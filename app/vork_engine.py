"""Vork as a fast GPU engine for Atelier's cards (title card, lower third).

Vork (https://github.com/voyager-so/vork) is an external tool of the creative-studio kit: a
source-available GPU renderer for 2D motion graphics and 3D scenes written as scene JSON. Atelier
only calls the unmodified ``vork`` binary; it never bundles or changes it (its licence forbids
redistributing modified versions).

On the test laptop (RTX 2050) Vork renders a 4 s 1080p card in about 9 s, HyperFrames in about
155 s, so ``hf-card`` uses Vork automatically for the templates it supports when the binary is
found, and HyperFrames otherwise (and for templates Vork has no version of, such as log-card).

The binary is found without the user starting anything: $VORK_BIN, then the kit layout
(``Tools/vork/vork.exe`` above this checkout), then the official installer locations, then PATH.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from app.errors import AtelierError, ValidationFailed

Runner = Callable[..., subprocess.CompletedProcess]
VORK_TEMPLATES = ("title-card", "lower-third")
_EXE = "vork.exe" if sys.platform == "win32" else "vork"


def find_vork(start: Path | None = None) -> Path | None:
    """The vork binary: $VORK_BIN, the kit folder above this checkout, the installer folders, PATH."""
    env = os.environ.get("VORK_BIN")
    if env and Path(env).is_file():
        return Path(env)
    here = (start or Path(__file__)).resolve()
    for parent in [here, *here.parents]:
        for candidate in (parent / "vork" / _EXE, parent / "Tools" / "vork" / _EXE):
            if candidate.is_file():
                return candidate
    local = os.environ.get("LOCALAPPDATA")
    for candidate in ([Path(local) / "Programs" / "vork" / _EXE] if local else []) + [Path.home() / ".local" / "bin" / "vork"]:
        if candidate.is_file():
            return candidate
    found = shutil.which("vork")
    return Path(found) if found else None


def _font_candidates() -> list[tuple[str, str]]:
    windir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    return [
        (os.environ.get("ATELIER_CARD_FONT", ""), os.environ.get("ATELIER_CARD_FONT_BOLD", "")),
        (str(windir / "segoeui.ttf"), str(windir / "segoeuib.ttf")),
        (str(windir / "arial.ttf"), str(windir / "arialbd.ttf")),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ]


def find_fonts() -> tuple[Path, Path] | None:
    """A regular and a bold font with Cyrillic glyphs (titles here are often Bulgarian)."""
    for regular, bold in _font_candidates():
        if regular and bold and Path(regular).is_file() and Path(bold).is_file():
            return Path(regular), Path(bold)
    return None


def _ease(keys: list[tuple[float, Any]]) -> list[list[Any]]:
    return [[round(t, 4), v] for t, v in keys]


def _fade_in_out(duration: float, start: float, *, out: bool = True) -> list[list[Any]]:
    keys = [(0.0, 0.0), (start, 0.0), (start + 0.45, 1.0)]
    if out:
        keys += [(max(start + 0.5, duration - 0.6), 1.0), (duration - 0.05, 0.0)]
    return _ease(keys)


def build_scene(
    template: str,
    values: dict[str, Any],
    *,
    duration: float,
    width: int,
    height: int,
    accent: str,
    fonts: tuple[str, str],
    image: str | None = None,
    fps: int = 30,
) -> dict[str, Any]:
    """Scene JSON for one card. Text is placed for 16:9, 9:16 and 1:1 from the frame size."""
    if template not in VORK_TEMPLATES:
        raise ValidationFailed(f"Vork has no {template}; use HyperFrames for it.")
    regular, bold = fonts
    short = min(width, height)
    nodes: list[dict[str, Any]] = []
    tracks: list[dict[str, Any]] = []
    render: dict[str, Any] = {"resolution": [width, height], "fps": fps, "duration": duration}

    if template == "title-card":
        render["background"] = "#0b0d10"
        if image:
            nodes.append({"name": "plate", "type": "path", "d": f"M0 0h{width}v{height}h-{width}Z",
                          "fill": {"image": "plate", "fit": "cover"}})
            tracks.append({"path": ["nodes", "plate", "scale"],
                           "keys": _ease([(0.0, [1.0, 1.0, 1]), (duration, [1.06, 1.06, 1])])})
            nodes.append({"name": "shade", "type": "path", "d": f"M0 0h{width}v{height}h-{width}Z",
                          "fill": "linear-gradient(180deg, rgba(5,7,10,0.35), rgba(5,7,10,0.85))"})
        kicker_size, title_size, sub_size = round(short * 0.032), round(short * 0.105), round(short * 0.04)
        top = round(height * 0.5 - title_size * 1.15)
        texts = [
            ("kicker", str(values.get("kicker") or "").upper(), bold, kicker_size, accent, top, 0.2, {"letter-spacing": kicker_size * 0.25}),
            ("title", str(values.get("title") or ""), bold, title_size, "#f4f1ea", top + round(kicker_size * 1.8), 0.45, {}),
            ("subtitle", str(values.get("subtitle") or ""), regular, sub_size, "#c9c3b8",
             top + round(kicker_size * 1.8) + round(title_size * 1.75), 0.95, {}),
        ]
        for name, content, font, size, colour, y, start, extra in texts:
            if not content:
                continue
            nodes.append({"name": name, "type": "text", "content": content, "font": font, "font-size": size, "fill": colour,
                          "width": width * 0.86, "text-align": "center", "translation": [width * 0.07, y + 24, 0], "opacity": 0, **extra})
            tracks.append({"path": ["nodes", name, "opacity"], "keys": _fade_in_out(duration, start)})
            tracks.append({"path": ["nodes", name, "translation"], "interpolation": "CUBICSPLINE",
                           "keys": _ease([(start, [width * 0.07, y + 24, 0]), (start + 0.6, [width * 0.07, y, 0])])})
        rule_y = top + round(kicker_size * 1.8) + round(title_size * 1.48)
        rule_w = round(width * 0.12)
        nodes.append({"name": "rule", "type": "path", "d": f"M0 0h{rule_w}v{max(3, round(short * 0.004))}h-{rule_w}Z",
                      "fill": accent, "translation": [(width - rule_w) / 2, rule_y, 0], "scale": [0, 1, 1]})
        tracks.append({"path": ["nodes", "rule", "scale"], "interpolation": "CUBICSPLINE",
                       "keys": _ease([(0.7, [0, 1, 1]), (1.3, [1, 1, 1]), (max(1.4, duration - 0.6), [1, 1, 1]), (duration - 0.05, [0, 1, 1])])})
    else:  # lower-third, transparent
        render["background"] = "transparent"
        name_size, role_size = round(short * 0.045), round(short * 0.021)
        name, role = str(values.get("name") or ""), str(values.get("role") or "")
        panel_w = round(max(len(name) * name_size * 0.6, len(role) * role_size * 0.75) + short * 0.07)
        panel_h = round(name_size * 1.25 + role_size * 2.2)
        x, y = round(width * 0.055), round(height - panel_h - height * 0.12)
        nodes.append({"name": "reveal", "type": "path", "d": f"M0 0h{panel_w + 20}v{panel_h}h-{panel_w + 20}Z",
                      "fill": "white", "scale": [0, 1, 1], "translation": [-10, 0, 0]})  # clip space = the bar's local space
        nodes.append({"name": "bar", "type": "node", "translation": [x, y, 0], "clip-path": "reveal", "children": [
            {"name": "panel", "type": "path", "d": f"M0 0h{panel_w}v{panel_h}h-{panel_w}Z", "fill": "rgba(12,16,20,0.88)"},
            {"name": "accent", "type": "path", "d": f"M0 0h{round(short * 0.007)}v{panel_h}h-{round(short * 0.007)}Z", "fill": accent},
            {"name": "name", "type": "text", "content": name, "font": bold, "font-size": name_size, "fill": "#f5f3ee",
             "translation": [round(short * 0.028), round(panel_h * 0.12), 0]},
            {"name": "role", "type": "text", "content": role.upper(), "font": regular, "font-size": role_size, "fill": accent,
             "letter-spacing": role_size * 0.18, "translation": [round(short * 0.03), round(panel_h * 0.12 + name_size * 1.35), 0]},
        ]})
        tracks.append({"path": ["nodes", "reveal", "scale"], "interpolation": "CUBICSPLINE",
                       "keys": _ease([(0.15, [0, 1, 1]), (0.85, [1, 1, 1]), (max(1.0, duration - 0.8), [1, 1, 1]), (duration - 0.1, [0, 1, 1])])})
        tracks.append({"path": ["nodes", "bar", "translation"], "interpolation": "CUBICSPLINE",
                       "keys": _ease([(0.15, [x - 18, y, 0]), (0.85, [x, y, 0])])})

    scene = {"version": 2, "composition": {"space": "2d", "viewBox": [0, 0, width, height]},
             "render": render, "nodes": nodes, "animation": [{"tracks": tracks}]}
    if image and template == "title-card":
        scene["images"] = {"plate": {"file": image}}  # a fill names an entry of this table, not a file
    return scene


class Vork:
    def __init__(self, *, runner: Runner | None = None, binary: Path | None = None) -> None:
        self._runner = runner or subprocess.run
        self._binary = binary if binary is not None else find_vork()

    @property
    def binary(self) -> Path | None:
        return self._binary

    def available(self) -> tuple[bool, str]:
        if self._binary is None:
            return False, "vork not found (set VORK_BIN or put it in Tools/vork; see the kit guide)."
        if find_fonts() is None:
            return False, "no font with Cyrillic found for Vork cards (set ATELIER_CARD_FONT / ATELIER_CARD_FONT_BOLD)."
        return True, str(self._binary)

    def write_project(self, project: Path, template: str, values: dict[str, Any], *, duration: float, width: int,
                      height: int, accent: str, image: Path | None = None) -> Path:
        fonts = find_fonts()
        if fonts is None:
            raise AtelierError("No font with Cyrillic glyphs for Vork; set ATELIER_CARD_FONT and ATELIER_CARD_FONT_BOLD.")
        project.mkdir(parents=True, exist_ok=True)
        image_ref = None
        if image is not None:
            target = project / f"plate{Path(image).suffix.lower() or '.png'}"
            shutil.copyfile(image, target)
            image_ref = target.name
        scene = build_scene(template, values, duration=duration, width=width, height=height, accent=accent,
                            fonts=(str(fonts[0]), str(fonts[1])), image=image_ref)
        path = project / "scene.json"
        path.write_text(json.dumps(scene, ensure_ascii=False, indent=1), encoding="utf-8")
        return path

    def render(self, scene: Path, out: Path, *, timeout: float = 1800) -> Path:
        """Render to `out`: .mp4 for opaque cards, .mov (ProRes 4444 with alpha) for overlays."""
        if self._binary is None:
            raise AtelierError("vork is not installed.")
        out = Path(out).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        argv = [str(self._binary), "render", str(Path(scene).resolve()), "--out", str(out)]
        try:
            proc = self._runner(argv, cwd=str(Path(scene).resolve().parent), capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise AtelierError(f"Vork render took longer than {int(timeout)} s.") from exc
        if proc.returncode != 0 or not out.is_file():
            tail = "\n".join((proc.stderr or proc.stdout or "").strip().splitlines()[-12:])
            raise AtelierError(f"Vork render failed (exit {proc.returncode}).\n{tail}")
        return out
