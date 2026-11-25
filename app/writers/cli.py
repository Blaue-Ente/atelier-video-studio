"""`python -m app series ...`: the writers room for an AI agent or a terminal."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from app.errors import AtelierError

TIER_CHOICES = ["basic", "good", "frontier", "local"]


def add_series_parser(sub: Any) -> None:
    series = sub.add_parser("series", help="Write whole series: bible, outline, pilot, episodes")
    cmds = series.add_subparsers(dest="series_command", required=True)

    formats = cmds.add_parser("formats", help="List writing formats")
    formats.add_argument("--json", action="store_true", dest="as_json")

    new = cmds.add_parser("new", help="Create a series")
    new.add_argument("--title", required=True)
    new.add_argument("--idea", default="")
    new.add_argument("--mode", choices=["serial", "episodic"], default=None)
    new.add_argument("--format", dest="format_id", required=True)
    new.add_argument("--episodes", type=int, default=None)
    new.add_argument("--minutes", type=float, default=None)
    new.add_argument("--cast", default="", help="Comma-separated character ids from the catalog")
    new.add_argument("--extra-cast", default="")
    new.add_argument("--style", default=None, help="Visual style id")
    new.add_argument("--aspect", default=None, choices=["16:9", "9:16"])
    new.add_argument("--tier", default=None, choices=TIER_CHOICES,
                     help="Writer tier (models are set in Settings); default from Settings")
    new.add_argument("--model", default=None, help="Exact writer model instead of a tier; ollama:<name> is local")
    new.add_argument("--language", default=None)
    new.add_argument("--json", action="store_true", dest="as_json")

    tiers = cmds.add_parser("tiers", help="Show the writer tiers and whether their models still exist")
    tiers.add_argument("--refresh", action="store_true", help="Reload the OpenRouter model catalog first")
    tiers.add_argument("--json", action="store_true", dest="as_json")

    lst = cmds.add_parser("list", help="List series")
    lst.add_argument("--json", action="store_true", dest="as_json")

    show = cmds.add_parser("show", help="Show a series with its bible, outline, pilot and episodes")
    show.add_argument("slug")
    show.add_argument("--json", action="store_true", dest="as_json")

    gen = cmds.add_parser("generate", help="Write a stage (runs here, saves after every step)")
    gen.add_argument("slug")
    gen.add_argument("--stage", choices=["bible", "outline", "pilot", "episodes", "all"], default="all")
    gen.add_argument("--episode", type=int, action="append", dest="episodes", default=None)
    gen.add_argument("--regenerate", action="store_true")
    gen.add_argument("--resume", action="store_true", help="Continue the run that stopped (other flags ignored)")
    gen.add_argument("--json", action="store_true", dest="as_json")

    setp = cmds.add_parser("set", help="Change settings of an existing series (model, language, ...)")
    setp.add_argument("slug")
    setp.add_argument("--tier", default=None, choices=TIER_CHOICES)
    setp.add_argument("--model", default=None, help="Exact writer model (switches the series to custom)")
    setp.add_argument("--language", default=None)
    setp.add_argument("--aspect", default=None, choices=["16:9", "9:16"])
    setp.add_argument("--style", default=None, help="Visual style id")
    setp.add_argument("--clear-notes", action="store_true", help="Remove all producer notes")
    setp.add_argument("--json", action="store_true", dest="as_json")

    refs = cmds.add_parser("refs", help="Style references: videos in the series folder or links to videos/channels")
    refs.add_argument("slug")
    refs.add_argument("--add", default=None, help="A YouTube/video URL, or a path to a video file to copy in")
    refs.add_argument("--notes", default="", help="What you like about it (hook, pace, voice ...)")
    refs.add_argument("--remove", default=None, help="Reference id to remove")
    refs.add_argument("--analyze", action="store_true", help="Analyse new references and update the style notes")
    refs.add_argument("--json", action="store_true", dest="as_json")

    review = cmds.add_parser("pilot-review", help="Approve the pilot or send it back with notes")
    review.add_argument("slug")
    verdict = review.add_mutually_exclusive_group(required=True)
    verdict.add_argument("--approve", action="store_true")
    verdict.add_argument("--reject", action="store_true")
    review.add_argument("--notes", default="")

    export = cmds.add_parser("export", help="Create a Montage project from the pilot or an episode")
    export.add_argument("slug")
    target = export.add_mutually_exclusive_group(required=True)
    target.add_argument("--pilot", action="store_true")
    target.add_argument("--episode", type=int)
    export.add_argument("--overwrite", action="store_true")
    export.add_argument("--json", action="store_true", dest="as_json")


def _print(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


async def run_series_command(rt: Any, args: argparse.Namespace) -> int:
    try:
        return await _dispatch(rt, args)
    except AtelierError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 1


def _echo(stage: str, done: int, total: int, message: str) -> None:
    print(f"{stage} {done}/{total} {message}", file=sys.stderr)


async def _dispatch(rt: Any, args: argparse.Namespace) -> int:
    from app.writers.api import create_series, review_pilot, series_payload, tiers_payload, update_series
    from app.writers.export import export_episode, export_pilot
    from app.writers.formats import get_format, list_formats

    cmd = args.series_command
    if cmd == "formats":
        items = [f.model_dump() for f in list_formats(rt.paths)]
        if args.as_json:
            _print(items)
        else:
            for f in items:
                m = f["minutes"]
                print(f"{f['id']:18} {f['default_mode']:9} {m.get('min'):g}-{m.get('max'):g} min  {f['name']}")
        return 0
    if cmd == "new":
        fmt = get_format(rt.paths, args.format_id)
        payload: dict[str, Any] = {
            "title": args.title,
            "idea": args.idea,
            "mode": args.mode or fmt.default_mode,
            "format_id": fmt.id,
            "episode_count": args.episodes or 6,
            "episode_minutes": args.minutes or fmt.minutes.get("default", 5),
            "cast": [c.strip() for c in args.cast.split(",") if c.strip()],
            "extra_cast": args.extra_cast,
            "style_id": args.style,
            "writer_model": args.model or "",
        }
        if args.tier:
            payload["writer_tier"] = args.tier
        if args.aspect:
            payload["aspect"] = args.aspect
        if args.language:
            payload["language"] = args.language
        series = create_series(rt, payload)
        if args.as_json:
            _print(series.model_dump())
        else:
            models = rt.writers.models_for(series)
            print(f"slug      {series.slug}")
            print(f"tier      {series.writer_tier}")
            print(f"model     {models['write']}")
        return 0
    if cmd == "tiers":
        if args.refresh:
            await rt.model_catalog.refresh()
        data = tiers_payload(rt)
        if args.as_json:
            _print(data)
            return 0
        fetched = data["catalog"]["fetched_at"] or "never (use --refresh)"
        print(f"catalog   {fetched}")
        for tier, model in data["tiers"].items():
            mark = " (default)" if tier == data["default_tier"] else ""
            state = data["status"][tier]
            price = ""
            if state.get("state") == "ok":
                price = f"  ${state['input_per_m']}/${state['output_per_m']} per 1M"
            print(f"{tier:9} {model:40} {state['state']}{price}{mark}")
        return 0
    if cmd == "list":
        items = rt.series_runner.list()
        if args.as_json:
            _print(items)
            return 0
        if not items:
            print("No series yet.")
        for item in items:
            state = (item.get("progress") or {}).get("state", "idle")
            print(
                f"{item['slug']:28} {item['mode']:9} {item['episode_count']} x "
                f"{item['episode_minutes']:g} min  {state}  {item['title']}"
            )
        return 0
    if cmd == "show":
        data = series_payload(rt, args.slug)
        if args.as_json:
            _print(data)
            return 0
        s = data["series"]
        print(f"{s['title']}  ({s['mode']}, {s['format_id']}, {s['episode_count']} x {s['episode_minutes']:g} min)")
        print(f"bible     {'yes' if data['bible'] else 'no'}")
        print(f"outline   {'yes' if data['outline'] else 'no'}")
        print(f"pilot     {data['pilot'].get('status')}")
        for e in data["episodes"]:
            mark = "written" if e["written"] else "-"
            print(f"  e{e['number']:02d}  {mark:8} {e.get('words') or '':>5}  {e['title']}")
        return 0
    if cmd == "set":
        changes: dict[str, Any] = {}
        if args.tier is not None:
            changes["writer_tier"] = args.tier
        if args.model is not None:
            changes["writer_model"] = args.model.strip()
        if args.language is not None:
            changes["language"] = args.language
        if args.aspect is not None:
            changes["aspect"] = args.aspect
        if args.style is not None:
            changes["style_id"] = args.style or None
        if args.clear_notes:
            changes["feedback"] = []
        update_series(rt, args.slug, changes)
        series = rt.series.load(args.slug)
        if args.as_json:
            _print(series.model_dump())
        else:
            print(f"tier      {series.writer_tier}")
            print(f"model     {rt.writers.models_for(series)['write']}")
            print(f"language  {series.language}")
            print(f"aspect    {series.aspect}")
            print(f"notes     {len(series.feedback)}")
        return 0
    if cmd == "generate":
        if args.resume:
            progress = await rt.series_runner.resume_now(args.slug, echo=_echo)
        else:
            progress = await rt.series_runner.run_now(
                args.slug, args.stage, args.episodes, regenerate=args.regenerate, echo=_echo
            )
        if progress.get("state") == "error":
            print(f"error: {progress.get('message')}", file=sys.stderr)
            return 1
        if args.as_json:
            _print(series_payload(rt, args.slug))
        return 0
    if cmd == "refs":
        refs = rt.writers.references
        if args.add:
            refs.add(args.slug, args.add, args.notes)
        if args.remove:
            refs.remove(args.slug, args.remove)
        if args.analyze:
            progress = await rt.series_runner.run_now(args.slug, "references", echo=_echo)
            if progress.get("state") == "error":
                print(f"error: {progress.get('message')}", file=sys.stderr)
                return 1
        data = refs.payload(args.slug)
        if args.as_json:
            _print(data)
            return 0
        print(f"folder    {data['folder']}  (drop video files here)")
        for item in data["items"]:
            done = "analysed" if item["analysis"] else "new"
            print(f"  {item['id']:30} {item['kind']:5} {done:8} {item['source']}  {item['notes']}")
        missing = [name for name, ok in data["tools"].items() if not ok]
        if missing:
            print(f"missing   {', '.join(missing)} (pip install yt-dlp faster-whisper)")
        if data["style"]:
            print(f"style     {data['style']['summary']}")
        return 0
    if cmd == "pilot-review":
        series = review_pilot(rt, args.slug, bool(args.approve), args.notes)
        print(f"pilot     {series.pilot['status']}")
        return 0
    if cmd == "export":
        if args.pilot:
            name = export_pilot(rt.montage, rt.series, args.slug, overwrite=args.overwrite)
        else:
            name = export_episode(rt.montage, rt.series, args.slug, args.episode, overwrite=args.overwrite)
        if args.as_json:
            _print({"project": name})
        else:
            print(f"project   {name}")
        return 0
    return 1
