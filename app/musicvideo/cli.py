"""`python -m app musicvideo ...`: a song folder in, a clip out (for MeloForge or an agent)."""

from __future__ import annotations

import json
from typing import Any

from app.errors import AtelierError


def add_musicvideo_parser(sub: Any) -> None:
    mv = sub.add_parser("musicvideo", help="Music video from a MeloForge song folder")
    cmds = mv.add_subparsers(dest="mv_command", required=True)

    create = cmds.add_parser("create", help="Analyse the song, plan shots and estimate (confirm to spend)")
    create.add_argument("--song-dir", required=True)
    create.add_argument("--mode", choices=["stills", "mixed", "video", "lyrics"], default="mixed",
                        help="lyrics = lyrics clip: few reused pictures, words in time with the song (needs Vork)")
    create.add_argument("--aspect", choices=["16x9", "9x16"], default="16x9")
    create.add_argument("--lyrics", action="store_true", default=None, dest="lyrics_on_screen",
                        help="Show the lyrics on screen (always on in lyrics mode)")
    create.add_argument("--local", action="store_true", dest="local_only", help="Free: local writer and local stills")
    create.add_argument("--budget", type=float, default=None, dest="budget_usd")
    create.add_argument("--notes", default="", help="Producer notes for the writer")
    create.add_argument("--writer-model", default=None)
    create.add_argument("--image-model", default=None)
    create.add_argument("--video-model", default=None)
    create.add_argument("--hd", action="store_true", help="1080p instead of 720p")
    create.add_argument("--lipsync", dest="lipsync_model", default=None,
                        help="Lip-sync model id for singing close-ups (see: musicvideo lipsync-models)")
    create.add_argument("--lipsync-max", type=int, default=None, help="How many sung lines get a singing close-up")
    create.add_argument("--sing-mode", dest="sing_mode", choices=["mixed", "singing", "story"], default=None,
                        help="mixed: up to --lipsync-max lines sing; singing: every sung line; story: no singing shots")
    create.add_argument("--singer", dest="singer_id", default=None,
                        help="Character id of a singer from the library (GET /api/singers): one face in every singing shot")
    create.add_argument("--still-motion", choices=["parallax", "kenburns"], default=None,
                        help="How stills move: 2.5D parallax (default when the depth model is on disk) or Ken Burns")
    create.add_argument("--name", default=None)
    create.add_argument("--confirm", action="store_true", help="Spend and render now, wait until done")
    create.add_argument("--json", action="store_true", dest="as_json")

    confirm = cmds.add_parser("confirm", help="Confirm the estimate, generate and render (waits)")
    confirm.add_argument("name")
    confirm.add_argument("--json", action="store_true", dest="as_json")

    status = cmds.add_parser("status", help="Show a clip project")
    status.add_argument("name")
    status.add_argument("--json", action="store_true", dest="as_json")

    lips = cmds.add_parser("lipsync-models", help="Lip-sync models, cheapest first (--refresh reloads fal prices)")
    lips.add_argument("--refresh", action="store_true")
    lips.add_argument("--json", action="store_true", dest="as_json")

    lst = cmds.add_parser("list", help="List clip projects")
    lst.add_argument("--json", action="store_true", dest="as_json")

    shift = cmds.add_parser("shift", help="Free fix: move the lyrics in time (whole text and/or single lines), then rerender")
    shift.add_argument("name")
    shift.add_argument("--all", type=float, default=0.0, help="Seconds for the whole text (- earlier, + later)")
    shift.add_argument("--line", action="append", default=[], metavar="SECTION:N=SECONDS",
                       help="Move one line on top of --all (ids: musicvideo status NAME --json, sections)")
    shift.add_argument("--no-render", action="store_true", help="Only store the fix")
    shift.add_argument("--json", action="store_true", dest="as_json")

    audio = cmds.add_parser("audio", help="Free fix: put the same song with another voice into the finished clip")
    audio.add_argument("name")
    audio.add_argument("--song-dir", required=True, help="The song folder of the new version (same length)")
    audio.add_argument("--json", action="store_true", dest="as_json")

    pub = cmds.add_parser("publish-video", help="Publish folder for a finished video file made elsewhere (MeloForge)")
    pub.add_argument("--video", required=True, help="The 16:9 MP4")
    pub.add_argument("--video-9x16", default=None, help="Its 9:16 version, when there is one")
    pub.add_argument("--song-dir", required=True)
    pub.add_argument("--source", choices=["visualizer", "loop"], required=True)
    pub.add_argument("--lyrics-on-screen", action="store_true")
    pub.add_argument("--no-social", action="store_true", help="Skip Shorts and TikTok")


def _print(data: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    est = data.get("estimate") or {}
    print(f"project   {data.get('project')}")
    print(f"title     {data.get('title')}")
    print(f"status    {data.get('status')}  {data.get('stage') or ''}  {data.get('pct') or 0}%")
    opts = data.get("options") or {}
    print(f"mode      {opts.get('mode_used') or opts.get('mode')}  aspect {opts.get('aspect')}  writer {opts.get('writer_model')}")
    print(f"estimate  ${est.get('amount_usd')}  budget {est.get('budget_usd')}  fits {est.get('fits_budget')}")
    for item in est.get("breakdown") or []:
        print(f"  - {item.get('item')}: ${item.get('usd')} {item.get('count', '')} {item.get('model') or ''}")
    if est.get("downgraded_to_stills"):
        print(f"  stills instead of video (budget): {', '.join(est['downgraded_to_stills'])}")
    shots = data.get("shots") or []
    if shots:
        moving = sum(1 for s in shots if s.get("motion") == "video")
        print(f"shots     {len(shots)} ({moving} moving)")
    print(f"spent     ${data.get('spent_usd')}")
    if data.get("outputs", {}).get("video"):
        print(f"video     {data['outputs']['video']}")
    if data.get("sync_report"):
        rep = data["sync_report"]
        print(f"sync      cuts {rep['cuts']}, max cut offset {rep['max_cut_offset_ms']} ms, drift {rep['drift_ms']} ms, "
              f"lyrics {rep['lyric_source']} ({rep['lines_heard']}/{rep['lines']} heard)")
    for warning in data.get("warnings") or []:
        print(f"warning   {warning}")
    if data.get("error"):
        print(f"error     {data['error']}")


async def run_musicvideo_command(rt: Any, args: Any) -> int:
    service = rt.musicvideo
    try:
        if args.mv_command == "create":
            payload = {k: getattr(args, k) for k in ("song_dir", "mode", "aspect", "lyrics_on_screen", "local_only",
                                                       "budget_usd", "notes", "writer_model", "image_model",
                                                       "video_model", "hd", "name", "lipsync_model", "lipsync_max", "still_motion",
                                                       "sing_mode", "singer_id")
                       if getattr(args, k) not in (None, "")}
            data = await service.create(payload)
            if args.confirm:
                data = await service.confirm(data["project"], wait=True)
            _print(data, args.as_json)
            return 1 if data.get("status") == "failed" else 0
        if args.mv_command == "confirm":
            data = await service.confirm(args.name, wait=True)
            _print(data, args.as_json)
            return 1 if data.get("status") == "failed" else 0
        if args.mv_command == "status":
            _print(service.public(service.load(args.name)), args.as_json)
            return 0
        if args.mv_command == "lipsync-models":
            from app.musicvideo.lipsync import catalog, gpu_memory_gb, refresh_prices

            if args.refresh:
                refresh_prices(rt.paths)
            gpu = gpu_memory_gb()
            models = catalog(rt.paths, gpu_gb=gpu, has_fal_key=bool(rt.secrets.get("fal")),
                             has_modal_lipsync_key=bool(rt.secrets.get("modal-lipsync")))
            if args.as_json:
                print(json.dumps({"gpu_gb": gpu, "models": models}, ensure_ascii=False, indent=2))
                return 0
            print(f"видеокарта: {gpu or '?'} GB")
            for m in models:
                state = "ok " if m["available"] else "-- "
                print(f"{state} {m['id']:45} 5 s ≈ ${m['example_5s_usd']:<6} {m['quality']:12} {m['why_not'] or m['note']}")
            return 0
        if args.mv_command == "shift":
            lines = {}
            for item in args.line:
                key, _, value = item.rpartition("=")
                if not key:
                    print(f"error: --line wants SECTION:N=SECONDS, got {item}")
                    return 2
                lines[key] = float(value)
            data = await service.set_lyric_shift(args.name, all_seconds=args.all, lines=lines,
                                                 rerender=not args.no_render, wait=True)
            _print(data, args.as_json)
            return 1 if data.get("status") == "failed" else 0
        if args.mv_command == "audio":
            _print(await service.replace_audio(args.name, args.song_dir), args.as_json)
            return 0
        if args.mv_command == "publish-video":
            videos = {"16x9": args.video, **({"9x16": args.video_9x16} if args.video_9x16 else {})}
            manifest = rt.publisher.publish_video(videos, args.song_dir, source=args.source,
                                                  lyrics_on_screen=args.lyrics_on_screen, social=not args.no_social)
            print(manifest["folder"])
            return 0
        if args.mv_command == "list":
            clips = service.list()
            if args.as_json:
                print(json.dumps(clips, ensure_ascii=False, indent=2))
            for clip in clips:
                print(f"{clip['project']}\t{clip['status']}\t{clip['title']}")
            return 0
    except AtelierError as exc:
        print(f"error: {exc.message}")
        return 2
    return 2
