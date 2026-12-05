from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from app.montage import parse_candidates
from app.redact import configure_logging
from app.runtime import build_runtime


def _utf8_stdio() -> None:
    """A piped stdout on Windows is cp1252; Bulgarian output would crash an agent reading it."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
    raw = sys.argv[1:] if argv is None else argv
    if raw[:1] == ["onboard"]:  # first-run setup; stdlib only, so it has its own flags
        from app.onboarding import main as onboard

        return onboard(raw[1:])
    configure_logging()
    parser = argparse.ArgumentParser(
        prog="python -m app",
        description="Atelier — private local AI video and image studio",
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("onboard", help="Check this machine and install the best local tools (--dry-run, --yes, --json)")
    serve = sub.add_parser("serve", help="Start the local web UI")
    serve.add_argument("--host", default=os.environ.get("ATELIER_HOST", "127.0.0.1"))
    serve.add_argument("--port", type=int, default=int(os.environ.get("ATELIER_PORT", "8765")))
    serve.add_argument("--no-browser", action="store_true")

    gen = sub.add_parser("generate", help="Submit a video job from the terminal")
    gen.add_argument("--provider", default="openrouter")
    gen.add_argument("--model", required=True)
    gen.add_argument("--prompt", required=True)
    gen.add_argument("--duration", type=int)
    gen.add_argument("--resolution")
    gen.add_argument("--aspect-ratio")
    gen.add_argument("--size")
    gen.add_argument("--audio", dest="generate_audio", action="store_true", default=None)
    gen.add_argument("--no-audio", dest="generate_audio", action="store_false")
    gen.add_argument("--seed", type=int)
    gen.add_argument("--first-frame", help="Path, http URL, or data URL")
    gen.add_argument("--last-frame")
    gen.add_argument("--style-ref", action="append", default=[], dest="style_refs")
    gen.add_argument("--character", dest="character_id")
    gen.add_argument("--style", dest="style_id")
    gen.add_argument("--first-frame-asset")
    gen.add_argument("--last-frame-asset")
    gen.add_argument("--provider-options", help="JSON object passed through as provider options")
    gen.add_argument("--wait", action="store_true", help="Poll until the job finishes")
    gen.add_argument("--json", action="store_true", dest="as_json")

    jobs = sub.add_parser("jobs", help="List local jobs")
    jobs.add_argument("--status")
    jobs.add_argument("--json", action="store_true", dest="as_json")
    jobs.add_argument("--limit", type=int, default=50)

    wait = sub.add_parser("wait", help="Wait for a job to finish")
    wait.add_argument("job_id")
    wait.add_argument("--json", action="store_true", dest="as_json")

    cancel = sub.add_parser("cancel", help="Cancel a job if the provider supports it")
    cancel.add_argument("job_id")

    retry = sub.add_parser("retry", help="Retry a previous job")
    retry.add_argument("job_id")
    retry.add_argument("--wait", action="store_true")

    models = sub.add_parser("models", help="List models for a provider")
    models.add_argument("--provider", default="openrouter")
    models.add_argument("--refresh", action="store_true")
    models.add_argument("--json", action="store_true", dest="as_json")
    models.add_argument("--images", action="store_true", help="List still-image models instead of video")

    img = sub.add_parser("image", help="Generate still images")
    img.add_argument("--provider", default="openrouter")
    img.add_argument("--model", required=True)
    img.add_argument("--prompt", required=True)
    img.add_argument("--negative-prompt")
    img.add_argument("--n", type=int, default=1)
    img.add_argument("--aspect-ratio")
    img.add_argument("--size")
    img.add_argument("--seed", type=int)
    img.add_argument("--character", dest="character_id", help="Character id from data/characters/")
    img.add_argument("--style", dest="style_id", help="Style id from data/styles/")
    img.add_argument("--ref", action="append", default=[], dest="refs", help="Reference image path, URL, or data URL")
    img.add_argument("--json", action="store_true", dest="as_json")

    gallery = sub.add_parser("gallery", help="List gallery assets")
    gallery.add_argument("--kind", choices=["image", "video", "audio"])
    gallery.add_argument("--tag")
    gallery.add_argument("--json", action="store_true", dest="as_json")
    gallery.add_argument("--limit", type=int, default=50)

    imp = sub.add_parser("import", help="Copy your own photos, clips or music into the gallery")
    imp.add_argument("files", nargs="+")
    imp.add_argument("--tag", action="append", default=[], dest="tags")
    imp.add_argument("--json", action="store_true", dest="as_json")

    char = sub.add_parser("character", help="Reference views of a character (import, list)")
    char_sub = char.add_subparsers(dest="character_command", required=True)
    cimp = char_sub.add_parser("import", help="Add reference images; the view is read from the file name")
    cimp.add_argument("character")
    cimp.add_argument("files", nargs="+")
    cimp.add_argument("--view", help="front, three_quarter, side, back, closeup or any (wins over the file name)")
    cimp.add_argument("--outfit", help="Outfit name (default: default)")
    cviews = char_sub.add_parser("views", help="List the tagged reference images of a character")
    cviews.add_argument("character")
    cmake = char_sub.add_parser("make-views", help="Make candidate views from one image (free, local ComfyUI); pick with the UI")
    cmake.add_argument("character")
    cmake.add_argument("--base", type=int, default=0, help="Index of the base image (see `character views`)")
    cmake.add_argument("--outfit", default="default", help="Outfit name from the character's outfits")
    cmake.add_argument("--view", action="append", dest="only_views", help="Only this view (repeatable)")
    cmake.add_argument("--seeds", type=int, default=2)

    join = sub.add_parser("join", help="Join clips and photos into one video (in the order given)")
    join.add_argument("--asset", action="append", default=[], dest="pieces", type=lambda v: ("asset", v),
                      help="Gallery asset id (repeatable)")
    join.add_argument("--file", action="append", default=[], dest="pieces", type=lambda v: ("file", v),
                      help="Local clip or photo (imported first; repeatable)")
    join.add_argument("--aspect", default="16:9", choices=["16:9", "9:16", "1:1"])
    join.add_argument("--fade", type=float, default=0.0, help="Crossfade seconds between pieces (0 = cut)")
    join.add_argument("--no-audio", action="store_true", help="Drop the clips' own sound")
    join.add_argument("--image-seconds", type=float, default=4.0, help="How long each photo stays on screen")
    join.add_argument("--music", default=None, help="Gallery asset id or local file of music to mix under")
    join.add_argument("--music-volume", type=float, default=0.25)
    join.add_argument("--title", default="")
    join.add_argument("--json", action="store_true", dest="as_json")

    narrate = sub.add_parser("narrate", help="Turn a script into narration WAV + SRT")
    narrate.add_argument("--text-file", required=True, help="Plain text or markdown script")
    narrate.add_argument("--engine", default="kokoro")
    narrate.add_argument("--voice", default="am_fenrir", help="Default Kokoro English voice (speed 1.0)")
    narrate.add_argument("--project", help="Project slug under data/projects/")
    narrate.add_argument("--wait", action="store_true", default=True)
    narrate.add_argument("--no-wait", dest="wait", action="store_false")
    narrate.add_argument("--json", action="store_true", dest="as_json")

    render = sub.add_parser("render", help="Assemble a montage project with ffmpeg")
    render.add_argument("--project", required=True)
    render.add_argument("--preview", action="store_true")
    render.add_argument("--shorts", action="store_true", help="9:16 Shorts export")
    render.add_argument("--wait", action="store_true", default=True)
    render.add_argument("--no-wait", dest="wait", action="store_false")
    render.add_argument("--json", action="store_true", dest="as_json")

    storyboard = sub.add_parser("storyboard", help="Split a project into beats (Grok JSON + rules)")
    storyboard.add_argument("project")
    storyboard.add_argument("--model", default=None)
    storyboard.add_argument("--json", action="store_true", dest="as_json")

    hook = sub.add_parser("hook", help="Propose three cold-open variants")
    hook.add_argument("project")
    hook.add_argument("--title", required=True)
    hook.add_argument("--thumbnail", default="")
    hook.add_argument("--model", default=None)
    hook.add_argument("--apply", type=int, default=None, help="Apply variant index after proposing")
    hook.add_argument("--json", action="store_true", dest="as_json")

    review = sub.add_parser("review", help="Lint beats; optionally run vision match")
    review.add_argument("project")
    review.add_argument("--lint-only", action="store_true")
    review.add_argument("--confirm", action="store_true")
    review.add_argument("--model", default=None)
    review.add_argument("--json", action="store_true", dest="as_json")

    stills = sub.add_parser("stills", help="Generate the beat stills (several candidates per beat; you pick one)")
    stills.add_argument("project")
    stills.add_argument("--candidates", type=int, default=None, help="Candidates per beat, 1-3 (default 2 for cast beats, else 1)")
    stills.add_argument("--animate", action="store_true")
    stills.add_argument("--confirm", action="store_true", help="Spend the money; without it only the estimate is printed")
    stills.add_argument("--json", action="store_true", dest="as_json")

    bench = sub.add_parser(
        "bench-i2v",
        help="Run N identical image-to-video jobs per model and write cost/latency CSV",
    )
    bench.add_argument(
        "--image",
        required=True,
        help="Gallery asset id or still-image path used as the first frame",
    )
    bench.add_argument("-n", "--runs", type=int, default=1, help="Identical jobs per model (default 1)")
    bench.add_argument(
        "--models",
        help="Comma-separated model ids (default: all fal i2v models, or the provider's i2v catalogue)",
    )
    bench.add_argument("--provider", default="fal")
    bench.add_argument(
        "--prompt",
        default="Subtle camera push-in, natural motion, cinematic lighting.",
    )
    bench.add_argument("--duration", type=int, default=5)
    bench.add_argument("--resolution")
    bench.add_argument("--aspect-ratio")
    bench.add_argument("--out", help="CSV path (default: output dir / bench-i2v.csv)")
    bench.add_argument("--json", action="store_true", dest="as_json")

    from app.writers.cli import add_series_parser

    add_series_parser(sub)
    pub = sub.add_parser("publish", help="Copy finished episodes/clips to Videos\Atelier ready to upload")
    pub.add_argument("names", nargs="*", help="Montage project names (or clip names with --clips)")
    pub.add_argument("--all", action="store_true", help="Every project that has a finished render")
    pub.add_argument("--clips", action="store_true", help="Music-video clips instead of Montage episodes")
    pub.add_argument("--no-vertical", action="store_true", help="Skip the 9:16 version")
    pub.add_argument("--no-social", action="store_true", help="Clips: skip the Shorts and the TikTok version")
    pub.add_argument("--open", action="store_true", help="Open the folder afterwards")
    pub.add_argument("--json", action="store_true", dest="as_json")

    from app.musicvideo.cli import add_musicvideo_parser

    add_musicvideo_parser(sub)
    _add_hyperframes_parsers(sub)

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    if args.command == "serve":
        return _serve(args)
    if args.command.startswith("hf-"):
        return _hyperframes_cmd(args)
    return asyncio.run(_async_cmd(args))


def _add_hyperframes_parsers(sub: Any) -> None:
    sub.add_parser("hf-templates", help="List the HyperFrames card/overlay templates")

    card = sub.add_parser("hf-card", help="Render an animated card or overlay from a HyperFrames template")
    card.add_argument("--template", required=True, help="log-card, title-card or lower-third (see hf-templates)")
    card.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE",
                      help="Template field (repeatable). In 'lines' use \\n between lines")
    card.add_argument("--lines-file", default=None, help="log-card: read the lines from a text file")
    card.add_argument("--image", default=None, help="Background still: local file or gallery asset id")
    card.add_argument("--duration", type=float, default=None)
    card.add_argument("--aspect", default="16:9", choices=["16:9", "9:16", "1:1"])
    card.add_argument("--accent", default="#ffb347", help="Accent colour (hex)")
    card.add_argument("--focus", default="50,30", help="Push-in centre on the still, in percent: x,y")
    card.add_argument("--quality", default="looks", choices=["draft", "looks", "delivery"])
    card.add_argument("--engine", default="auto", choices=["auto", "vork", "hyperframes"],
                      help="auto: Vork (GPU, ~15x faster) for title-card and lower-third when it is installed, "
                           "else HyperFrames")
    card.add_argument("--out", default=None, help="Output file (default: the project's renders folder)")
    card.add_argument("--no-render", action="store_true", help="Only write the project (edit it, then hf-render)")
    card.add_argument("--no-gallery", action="store_true", help="Do not import the result into the gallery")
    card.add_argument("--json", action="store_true", dest="as_json")

    hfr = sub.add_parser("hf-render", help="Render any HyperFrames project folder to MP4")
    hfr.add_argument("project")
    hfr.add_argument("--out", default=None)
    hfr.add_argument("--variables", default=None, help="JSON object of composition variables")
    hfr.add_argument("--transparent", action="store_true", help="WebM with alpha (for overlays)")
    hfr.add_argument("--quality", default="looks", choices=["draft", "looks", "delivery"])
    hfr.add_argument("--json", action="store_true", dest="as_json")

    hfo = sub.add_parser("hf-overlay", help="Lay a transparent HyperFrames WebM over a clip")
    hfo.add_argument("--video", required=True, help="Base clip: local file or gallery asset id")
    hfo.add_argument("--overlay", required=True,
                     help="Transparent .webm (HyperFrames) or .mov (Vork) from hf-card --template lower-third")
    hfo.add_argument("--at", type=float, default=0.0, help="Second at which the overlay starts")
    hfo.add_argument("--out", required=True)
    hfo.add_argument("--no-gallery", action="store_true")
    hfo.add_argument("--json", action="store_true", dest="as_json")


def _vork_card(args: argparse.Namespace, hf: Any, resolve_media: Any, to_gallery: Any) -> dict[str, Any]:
    """hf-card rendered by Vork (external GPU renderer of the kit), same fields as the HyperFrames template."""
    import re
    import time

    from app.errors import ValidationFailed
    from app.hyperframes import RESOLUTIONS, TEMPLATES
    from app.vork_engine import Vork

    template = TEMPLATES[args.template]
    values: dict[str, Any] = dict(template.defaults)
    for item in args.set:
        if "=" not in item:
            raise ValidationFailed(f"--set expects FIELD=VALUE, got '{item}'")
        key, value = item.split("=", 1)
        if key.strip() not in template.fields:
            raise ValidationFailed(f"{template.name} has no field {key.strip()}. Fields: {', '.join(template.fields)}")
        values[key.strip()] = value.replace("\\n", "\n")
    if not re.fullmatch(r"#[0-9a-fA-F]{3,8}", args.accent or ""):
        raise ValidationFailed("accent must be a hex colour such as #ffb347.")
    duration = float(args.duration or template.default_duration)
    if not 1.0 <= duration <= 60.0:
        raise ValidationFailed("duration must be between 1 and 60 seconds.")
    width, height = RESOLUTIONS[args.aspect]
    image = resolve_media(args.image) if args.image and template.uses_image else None
    project = hf.work_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{args.template}-vork"
    vork = Vork()
    scene = vork.write_project(project, args.template, values, duration=duration, width=width, height=height,
                               accent=args.accent, image=image)
    result: dict[str, Any] = {"project": str(project), "engine": "vork", "scene": str(scene)}
    if args.no_render:
        return result
    out = Path(args.out).expanduser() if args.out else project / "renders" / (
        f"{args.template}.mov" if template.transparent else f"{args.template}.mp4")
    if template.transparent and out.suffix.lower() != ".mov":
        out = out.with_suffix(".mov")  # Vork keeps alpha only in ProRes 4444 .mov
    if not args.as_json:
        print(f"project   {project}\nrendering with Vork ({vork.binary}) …", flush=True)
    vork.render(scene, out)
    result["file"] = str(out)
    if not args.no_gallery and not template.transparent:
        result["asset"] = to_gallery(out, args.template, ["vork", args.template], "vork")
    return result


def _hyperframes_cmd(args: argparse.Namespace) -> int:
    from app.errors import AtelierError, ValidationFailed
    from app.hyperframes import TEMPLATES, HyperFrames
    from app.paths import Paths
    from app.vork_engine import VORK_TEMPLATES, Vork

    if args.command == "hf-templates":
        for t in TEMPLATES.values():
            alpha = " (transparent)" if t.transparent else ""
            print(f"{t.name}{alpha}: {t.description}")
            for key, label in t.fields.items():
                print(f"    {key:9} {label}")
        return 0

    paths = Paths.from_env()
    hf = HyperFrames(paths)
    rt = None

    def runtime():
        nonlocal rt
        if rt is None:
            rt = build_runtime()
        return rt

    def resolve_media(value: str) -> Path:
        p = Path(value).expanduser()
        if p.is_file():
            return p
        return Path(runtime().gallery.get(value).path)

    def to_gallery(path: Path, kind_title: str, tags: list[str], engine: str = "hyperframes") -> str | None:
        asset = runtime().gallery.ingest_path(path, kind="video", title=kind_title, tags=tags, source="generated",
                                              provider=engine, model=engine)
        return asset.id

    def pick_engine() -> str:
        """auto: Vork for the templates it has, when installed; HyperFrames otherwise."""
        if args.engine == "hyperframes" or args.template not in VORK_TEMPLATES:
            if args.engine == "vork":
                raise ValidationFailed(f"Vork has no {args.template}; use --engine hyperframes.")
            return "hyperframes"
        ok, why = Vork().available()
        if ok:
            return "vork"
        if args.engine == "vork":
            raise AtelierError(why)
        return "hyperframes"

    try:
        result: dict[str, Any] = {}
        engine = pick_engine() if args.command == "hf-card" else "hyperframes"
        if engine == "hyperframes":
            ok, how = hf.available()
            if not ok:
                raise AtelierError(how)
        if args.command == "hf-card" and engine == "vork":
            result.update(_vork_card(args, hf, resolve_media, to_gallery))
        elif args.command == "hf-card":
            values: dict[str, Any] = {}
            for item in args.set:
                if "=" not in item:
                    raise ValidationFailed(f"--set expects FIELD=VALUE, got '{item}'")
                key, value = item.split("=", 1)
                values[key.strip()] = value.replace("\\n", "\n")
            if args.lines_file:
                values["lines"] = Path(args.lines_file).expanduser().read_text(encoding="utf-8")
            try:
                fx, fy = (float(v) for v in args.focus.split(","))
            except ValueError as exc:
                raise ValidationFailed("--focus expects two numbers: x,y") from exc
            image = resolve_media(args.image) if args.image else None
            project = hf.build_project(args.template, values, image=image, duration=args.duration,
                                       aspect=args.aspect, accent=args.accent, focus=(fx, fy))
            result["project"] = str(project)
            if not args.no_render:
                transparent = TEMPLATES[args.template].transparent
                out = Path(args.out).expanduser() if args.out else project / "renders" / (
                    f"{args.template}.webm" if transparent else f"{args.template}.mp4")
                if not args.as_json:
                    print(f"project   {project}\nrendering … (≈25–30 s per second of video)", flush=True)
                hf.render(project, out, transparent=transparent, quality=args.quality)
                result["file"] = str(out)
                if not args.no_gallery and not transparent:
                    result["asset"] = to_gallery(out, f"{args.template}", ["hyperframes", args.template])
        elif args.command == "hf-render":
            out = Path(args.out).expanduser() if args.out else Path(args.project) / "renders" / (
                "render.webm" if args.transparent else "render.mp4")
            variables = json.loads(args.variables) if args.variables else None
            hf.render(Path(args.project), out, transparent=args.transparent, quality=args.quality,
                      variables=variables)
            result["file"] = str(out)
        elif args.command == "hf-overlay":
            out = hf.overlay(resolve_media(args.video), Path(args.overlay).expanduser(),
                             Path(args.out).expanduser(), at=args.at)
            result["file"] = str(out)
            if not args.no_gallery:
                result["asset"] = to_gallery(out, out.stem, ["hyperframes", "overlay"])
        if args.as_json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            for k, v in result.items():
                print(f"{k:9} {v}")
        return 0
    except (AtelierError, json.JSONDecodeError, OSError) as exc:
        print(f"error: {getattr(exc, 'message', exc)}", file=sys.stderr)
        return 1


def _publish_cmd(rt: Any, args: argparse.Namespace) -> int:
    from app.errors import AtelierError

    names = list(args.names)
    if args.all and args.clips:
        names = [c["project"] for c in rt.musicvideo.list() if c.get("status") == "done"]
    elif args.all:
        for item in rt.montage.list_projects():
            name = item.get("name") if isinstance(item, dict) else getattr(item, "name", None)
            try:
                project = rt.montage.store.load(name)
            except Exception:
                continue
            final = Path(project.last_render_path or "")
            if final.is_file() and final.name != "preview.mp4":
                names.append(name)
    if not names:
        print("Нищо за публикуване: дай имена или --all.")
        return 2
    results, failed = [], 0
    for name in names:
        try:
            if args.clips:
                manifest = rt.publisher.publish_clip(name, vertical=not args.no_vertical,
                                                       social=not args.no_social)
            else:
                manifest = rt.publisher.publish(name, vertical=not args.no_vertical)
            results.append(manifest)
            if not args.as_json:
                print(f"ok     {name}	{manifest['folder']}")
            if args.open:
                rt.publisher.open(Path(manifest["folder"]))
        except AtelierError as exc:
            failed += 1
            results.append({"project": name, "error": exc.message})
            if not args.as_json:
                print(f"skip   {name}	{exc.message}")
    if args.as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    return 1 if failed and failed == len(names) else 0


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from app.server import create_app

    host = args.host
    port = args.port
    if host not in {"127.0.0.1", "localhost", "::1"}:
        print(
            f"Warning: binding to {host} exposes this app on the network with no login.",
            file=sys.stderr,
        )
    if not args.no_browser:
        _open_browser(f"http://127.0.0.1:{port}/" if host in {"0.0.0.0", "::"} else f"http://{host}:{port}/")
    uvicorn.run(create_app(), host=host, port=port, log_level="info")
    return 0


MEDIA_KINDS = {
    **{s: "image" for s in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")},
    **{s: "video" for s in (".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi")},
    **{s: "audio" for s in (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac")},
}


def _import_file(rt, path_text: str, tags: list[str]):
    from app.errors import ValidationFailed

    path = Path(path_text).expanduser()
    kind = MEDIA_KINDS.get(path.suffix.lower())
    if kind is None:
        raise ValidationFailed(f"Непознат вид файл: {path.name}")
    return rt.gallery.ingest_path(path, kind=kind, title=path.stem, tags=tags or ["upload"], source="upload")


async def _character_cmd(rt, args: argparse.Namespace) -> int:
    from app.character_views import DEFAULT_OUTFIT, DEFAULT_VIEW, view_entries, view_from_filename
    from app.errors import AtelierError
    from app.images import file_to_data_url

    store = rt.consistency
    if not store.has_character(args.character):
        print(f"Няма такъв герой: {args.character}", file=sys.stderr)
        return 2
    try:
        if args.character_command == "views":
            for entry in view_entries(store.get_character(args.character)):
                print(f"{entry['index']}  {entry['view']}/{entry['outfit']}")
            return 0
        if args.character_command == "make-views":
            from app.characters.views import generate_views

            errors: list[str] = []
            made = await generate_views(
                rt.image_service, args.character, base_index=args.base, outfit=args.outfit,
                views=args.only_views, seeds=max(1, min(args.seeds, 3)), errors=errors,
            )
            for view, ids in made.items():
                print(f"{view}: {' '.join(ids) or '-'}")
            for line in errors:
                print(f"skipped {line}", file=sys.stderr)
            return 0
        for text in args.files:
            path = Path(text).expanduser()
            view = args.view or view_from_filename(path.name) or DEFAULT_VIEW
            outfit = args.outfit or DEFAULT_OUTFIT
            store.add_image("character", args.character, file_to_data_url(path), view=view, outfit=outfit)
            print(f"{path.name} → {view}/{outfit}")
        return 0
    except (AtelierError, OSError) as exc:
        print(f"error: {getattr(exc, 'message', exc)}", file=sys.stderr)
        return 1


async def _media_cmd(rt, args: argparse.Namespace) -> int:
    from app.errors import AtelierError

    try:
        if args.command == "import":
            assets = [_import_file(rt, f, args.tags) for f in args.files]
            if args.as_json:
                print(json.dumps([a.to_public_dict() for a in assets], indent=2, ensure_ascii=False))
            else:
                for a in assets:
                    print(f"{a.id}  {a.kind:5}  {a.title}")
            return 0
        if not args.pieces:
            print("error: give at least one --asset or --file", file=sys.stderr)
            return 1
        items = []
        for source, value in args.pieces:
            asset_id = _import_file(rt, value, ["upload"]).id if source == "file" else value
            items.append({"asset_id": asset_id})
        music = args.music
        if music and Path(music).expanduser().is_file():
            music = _import_file(rt, music, ["music"]).id
        asset = await asyncio.to_thread(
            rt.joiner.join, items, aspect=args.aspect, keep_audio=not args.no_audio, fade=args.fade,
            image_seconds=args.image_seconds, music_asset_id=music, music_volume=args.music_volume,
            title=args.title,
        )
        if args.as_json:
            print(json.dumps(asset.to_public_dict(), indent=2, ensure_ascii=False))
        else:
            print(f"asset     {asset.id}")
            print(f"file      {asset.path}")
        return 0
    except AtelierError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 1


async def _async_cmd(args: argparse.Namespace) -> int:
    rt = build_runtime()
    try:
        if args.command == "generate":
            payload = _generate_payload(args)
            job = await rt.service.submit(payload)
            if args.wait:
                job = await rt.worker.wait_for(job.id)
            _print_job(job, as_json=args.as_json)
            return 0 if job.status == "completed" or not args.wait else 1
        if args.command in {"import", "join"}:
            return await _media_cmd(rt, args)
        if args.command == "jobs":
            items = rt.db.list_jobs(status=args.status, limit=args.limit)
            if args.as_json:
                print(json.dumps([j.to_public_dict() for j in items], indent=2))
            else:
                if not items:
                    print("No jobs yet.")
                    return 0
                for job in items:
                    cost = f"${job.actual_cost:.4f}" if job.actual_cost is not None else "-"
                    print(f"{job.id}\t{job.status:12}\t{job.provider}/{job.model}\t{cost}\t{job.prompt[:60]}")
            return 0
        if args.command == "wait":
            job = await rt.worker.wait_for(args.job_id)
            _print_job(job, as_json=args.as_json)
            return 0 if job and job.status == "completed" else 1
        if args.command == "cancel":
            job = await rt.service.cancel(args.job_id)
            _print_job(job, as_json=False)
            return 0
        if args.command == "retry":
            job = await rt.service.retry(args.job_id)
            if args.wait:
                job = await rt.worker.wait_for(job.id)
            _print_job(job, as_json=False)
            return 0
        if args.command == "models":
            if args.images:
                items = await rt.image_registry.list_models(args.provider, force_refresh=args.refresh)
                if args.as_json:
                    print(json.dumps([m.to_dict() for m in items], indent=2))
                else:
                    for model in items:
                        aspects = ",".join(model.supported_aspect_ratios) or "-"
                        print(f"{model.id}\t{model.name}\taspect={aspects}")
                return 0
            items = await rt.registry.list_models(args.provider, force_refresh=args.refresh)
            if args.as_json:
                print(json.dumps([m.to_dict() for m in items], indent=2))
            else:
                for model in items:
                    durs = ",".join(str(x) for x in model.supported_durations) or "-"
                    print(f"{model.id}\t{model.name}\tdurations={durs}")
            return 0
        if args.command == "image":
            payload = {
                "provider": args.provider,
                "model": args.model,
                "prompt": args.prompt,
                "negative_prompt": args.negative_prompt,
                "n": args.n,
                "aspect_ratio": args.aspect_ratio,
                "size": args.size,
                "seed": args.seed,
                "character_id": args.character_id,
                "style_id": args.style_id,
                "input_images": args.refs,
            }
            result = await rt.image_service.generate(payload)
            if args.as_json:
                print(json.dumps(result, indent=2))
            else:
                job = result["job"]
                print(f"id        {job['id']}")
                print(f"status    {job['status']}")
                print(f"provider  {job['provider']}")
                print(f"model     {job['model']}")
                estimate = result.get("estimate") or {}
                if estimate.get("known"):
                    print(f"estimate  ${estimate.get('amount_usd')}")
                else:
                    print("estimate  unknown")
                print(f"actual    {result.get('actual_cost') if result.get('actual_cost') is not None else '-'}")
                for asset in result.get("assets") or []:
                    print(f"asset     {asset['id']}  {asset['path']}")
            return 0 if result["job"]["status"] == "completed" else 1
        if args.command == "narrate":
            text_path = Path(args.text_file)
            script = text_path.read_text(encoding="utf-8")
            name = args.project or text_path.stem
            rt.montage.split_into_project(name, script)
            project = rt.montage.get_project(name)
            project.engine = args.engine
            project.voice = args.voice
            rt.montage.store.save(project)
            job = rt.montage.enqueue(name, kind="narrate", extra={"engine": args.engine, "voice": args.voice})
            if args.wait:
                job = await rt.worker.wait_for(job.id)
            _print_job(job, as_json=args.as_json)
            if job.status == "completed" and not args.as_json:
                extra = json.loads(job.extra_json or "{}")
                result = extra.get("result") or {}
                if result.get("narration_path"):
                    print(f"narration {result['narration_path']}")
                if result.get("srt_path"):
                    print(f"srt       {result['srt_path']}")
            return 0 if job.status == "completed" or not args.wait else 1
        if args.command == "render":
            job = rt.montage.enqueue(
                args.project,
                kind="render",
                extra={"preview": bool(args.preview), "shorts": bool(args.shorts)},
            )
            if args.wait:
                job = await rt.worker.wait_for(job.id)
            _print_job(job, as_json=args.as_json)
            return 0 if job.status == "completed" or not args.wait else 1
        if args.command == "storyboard":
            result = await rt.montage.storyboard(args.project, model=args.model, regenerate=True)
            if args.as_json:
                print(json.dumps({k: v for k, v in result.items() if k != "project"}, indent=2))
            else:
                print(f"beats     {result['meta']['beats']}")
                print(f"source    {result['meta']['source']}")
                if result["meta"].get("note"):
                    print(f"note      {result['meta']['note']}")
                print(result.get("markdown") or "")
            return 0
        if args.command == "hook":
            result = await rt.montage.hook_propose(
                args.project, title=args.title, thumbnail=args.thumbnail, model=args.model
            )
            if args.apply is not None:
                project = rt.montage.hook_apply(args.project, args.apply)
                result["applied"] = args.apply
                result["project"] = project.to_dict()
            if args.as_json:
                print(json.dumps({k: v for k, v in result.items() if k != "project"}, indent=2))
            else:
                for index, variant in enumerate(result.get("variants") or []):
                    print(f"[{index}] {variant.get('kind')}  score {variant.get('score')}/{variant.get('max')}")
                    print(variant.get("text", ""))
                    print(f"pivot: {variant.get('pivot')}")
                    print("---")
            return 0
        if args.command == "review":
            result = await rt.montage.review(
                args.project,
                model=args.model,
                confirm=bool(args.confirm),
                lint_only=bool(args.lint_only),
            )
            if args.as_json:
                print(json.dumps({k: v for k, v in result.items() if k != "project"}, indent=2))
            else:
                lint = result.get("lint") or {}
                print(f"lint      {'pass' if lint.get('ok') else 'flags'}")
                for flag in lint.get("flags") or []:
                    print(f"  {flag.get('code')}  {flag.get('beat_id')}  {flag.get('detail')}")
                if result.get("confirm_required"):
                    est = (result.get("estimate") or {}).get("amount_usd")
                    print(f"vision    confirm required (estimate ${est})")
            return 0
        if args.command == "stills":
            args.candidates = parse_candidates(args.candidates)
            if not args.confirm:
                result = await rt.montage.estimate_beat_frames(
                    args.project, animate=bool(args.animate), candidates=args.candidates
                )
            else:
                result = await rt.montage.generate_beat_frames(
                    args.project, confirm=True, animate=bool(args.animate), candidates=args.candidates
                )
            if args.as_json:
                print(json.dumps({k: v for k, v in result.items() if k != "project"}, indent=2))
            elif not args.confirm:
                print(f"beats     {result.get('needed')}")
                print(f"estimate  ${(result.get('estimate') or {}).get('amount_usd')}  (add --confirm to generate)")
                for item in result.get("beats") or []:
                    print(f"  {item['beat_id']}  x{item.get('candidates')}")
            else:
                print(f"filled    {len(result['filled'])}")
                print(f"failed    {len(result['failed'])}")
                print(f"spent     ${result['spent_usd']}")
            return 0
        if args.command == "bench-i2v":
            from app.bench import run_bench_i2v

            models = [item.strip() for item in (args.models or "").split(",") if item.strip()]
            out = Path(args.out).expanduser() if args.out else None
            rows = await run_bench_i2v(
                rt,
                image=args.image,
                runs=args.runs,
                models=models or None,
                provider=args.provider,
                prompt=args.prompt,
                duration=args.duration,
                resolution=args.resolution,
                aspect_ratio=args.aspect_ratio,
                out=out,
            )
            dest = out or (rt.settings.output_dir() / "bench-i2v.csv")
            if args.as_json:
                print(json.dumps({"csv": str(dest), "rows": rows}, indent=2))
            else:
                print(f"csv       {dest}")
                print(f"rows      {len(rows)}")
                for row in rows:
                    cost = row.get("estimated_cost_usd") or "-"
                    print(
                        f"{row['model']}\trun {row['run']}\t{row['status']:12}\t"
                        f"{row['latency_seconds']}s\t${cost}\t{row.get('output_path') or '-'}"
                    )
            failed = any(row.get("status") not in {"completed"} for row in rows)
            return 1 if failed else 0
        if args.command == "series":
            from app.writers.cli import run_series_command

            return await run_series_command(rt, args)
        if args.command == "publish":
            return _publish_cmd(rt, args)
        if args.command == "musicvideo":
            from app.musicvideo.cli import run_musicvideo_command

            return await run_musicvideo_command(rt, args)
        if args.command == "character":
            return await _character_cmd(rt, args)
        if args.command == "gallery":
            items = rt.gallery.list(kind=args.kind, tag=args.tag, limit=args.limit)
            if args.as_json:
                print(json.dumps([a.to_public_dict() for a in items], indent=2))
            else:
                if not items:
                    print("Gallery is empty.")
                    return 0
                for asset in items:
                    cost = f"${asset.cost:.4f}" if asset.cost is not None else "-"
                    print(
                        f"{asset.id}\t{asset.kind:6}\t{asset.provider}/{asset.model}\t{cost}\t{asset.title or (asset.prompt or '')[:50]}"
                    )
            return 0
        return 1
    finally:
        await rt.worker.stop()


def _generate_payload(args: argparse.Namespace) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "provider": args.provider,
        "model": args.model,
        "prompt": args.prompt,
        "duration": args.duration,
        "resolution": args.resolution,
        "aspect_ratio": args.aspect_ratio,
        "size": args.size,
        "generate_audio": args.generate_audio,
        "seed": args.seed,
        "first_frame": args.first_frame,
        "last_frame": args.last_frame,
        "style_references": args.style_refs,
        "character_id": getattr(args, "character_id", None),
        "style_id": getattr(args, "style_id", None),
        "first_frame_asset_id": getattr(args, "first_frame_asset", None),
        "last_frame_asset_id": getattr(args, "last_frame_asset", None),
    }
    if args.provider_options:
        payload["provider_options"] = json.loads(args.provider_options)
    return payload


def _print_job(job: Any, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(job.to_public_dict(), indent=2))
        return
    print(f"id        {job.id}")
    print(f"status    {job.status}")
    print(f"provider  {job.provider}")
    kind = getattr(job, "kind", "") or ""
    if kind == "narrate":
        print(f"engine    {job.model}")
    elif kind == "render":
        print(f"encoder   ffmpeg")
    else:
        print(f"model     {job.model}")
    if job.estimated_known:
        print(f"estimate  ${job.estimated_cost}")
    else:
        print("estimate  unknown")
    print(f"actual    {job.actual_cost if job.actual_cost is not None else '-'}")
    if job.output_path:
        print(f"output    {job.output_path}")
    if job.error_message:
        print(f"error     {job.error_message}")


def _open_browser(url: str) -> None:
    import threading
    import time
    import webbrowser

    def _go() -> None:
        time.sleep(0.8)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_go, daemon=True).start()
