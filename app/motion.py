from __future__ import annotations

LEGACY_ZOOM = "min(zoom+0.0008,1.12)"


def zoompan_filter(motion: str | None, *, frames: int, width: int, height: int, fps: int) -> str:
    """Ken Burns / crop expression for a still. `motion=None` is the v1.2.2 preset."""
    d = max(1, int(frames))
    tail = f"d={d}:s={width}x{height}:fps={fps}"
    if not motion:
        return (
            f"zoompan=z='{LEGACY_ZOOM}':{tail}:"
            "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        )
    named = (motion or "push_in").strip().lower()
    if named == "hold":
        z, x, y = "1", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif named == "push_in":
        z, x, y = "min(zoom+0.0016,1.18)", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif named == "pull_out":
        z, x, y = "if(eq(on,1),1.18,max(zoom-0.0014,1.0))", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif named == "pan_left":
        z, x, y = "1.12", "iw/2-(iw/zoom/2)-on*0.35", "ih/2-(ih/zoom/2)"
    elif named == "pan_right":
        z, x, y = "1.12", "iw/2-(iw/zoom/2)+on*0.35", "ih/2-(ih/zoom/2)"
    elif named == "tilt_up":
        z, x, y = "1.12", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)-on*0.28"
    elif named == "tilt_down":
        z, x, y = "1.12", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)+on*0.28"
    elif named == "punch_in":
        z, x, y = "1.15", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif named == "shake":
        z, x, y = "1.08", "iw/2-(iw/zoom/2)+8*sin(on/2)", "ih/2-(ih/zoom/2)+6*sin(on/3)"
    else:
        z, x, y = "min(zoom+0.0016,1.18)", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    return f"zoompan=z='{z}':{tail}:x='{x}':y='{y}'"


def xfade_name(transition: str | None) -> str | None:
    named = (transition or "cut").strip().lower()
    if named in {"cut", "match_cut", ""}:
        return None
    if named == "dip_black":
        return "fadeblack"
    if named == "whip":
        return "slideleft"
    if named == "fade":
        return "fade"
    return None
