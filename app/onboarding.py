"""First-run setup: check this machine, pick the best local tools from a catalog, install them.

Standard library only, so it runs before anything else is installed. The same file lives in
Atelier (app/onboarding.py) and MeloForge (backend/app/onboarding.py); each app has its own
catalog JSON. Nothing is installed without a plan shown first and a yes (or --yes).

    python -m app.onboarding                 probe, show the plan, ask, install
    python -m app.onboarding --dry-run       probe and show the plan only
    python -m app.onboarding --json          machine-readable probe + plan
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

GB = 1024 ** 3


# ---------------------------------------------------------------- probe

def _run(cmd: list[str], timeout: float = 20) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                             encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def _ram_gb() -> float:
    if sys.platform == "win32":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return round(status.ullTotalPhys / GB, 1)
        return 0.0
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / GB, 1)
    except (ValueError, OSError, AttributeError):
        return 0.0


def _gpu() -> dict[str, Any]:
    line = _run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version",
                 "--format=csv,noheader,nounits"])
    if line:
        name, mem, driver = [p.strip() for p in line.splitlines()[0].split(",")[:3]]
        return {"vendor": "nvidia", "name": name, "vram_gb": round(float(mem) / 1024, 1), "driver": driver}
    if sys.platform == "darwin" and platform.machine() == "arm64":
        return {"vendor": "apple", "name": "Apple Silicon", "vram_gb": _ram_gb() * 0.6, "driver": ""}
    if sys.platform == "win32":
        names = _run(["powershell", "-NoProfile", "-Command",
                      "(Get-CimInstance Win32_VideoController).Name"])
        if names:
            return {"vendor": "other", "name": names.splitlines()[0], "vram_gb": 0.0, "driver": ""}
    return {"vendor": "none", "name": "", "vram_gb": 0.0, "driver": ""}


def _cpu_name() -> str:
    if sys.platform == "win32":
        name = _run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).Name"])
        if name:
            return name.splitlines()[0].strip()
    return platform.processor() or platform.machine()


def _http_ok(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as resp:  # noqa: S310 - fixed localhost URLs
            return resp.status < 500
    except Exception:  # noqa: BLE001 - any failure means "not running"
        return False


def _ollama_models() -> list[str]:
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=2) as resp:  # noqa: S310
            return [m["name"] for m in json.load(resp).get("models", [])]
    except Exception:  # noqa: BLE001
        text = _run(["ollama", "list"]) if shutil.which("ollama") else ""
        return [ln.split()[0] for ln in text.splitlines()[1:] if ln.strip()]


def probe(root: Path) -> dict[str, Any]:
    """What this machine has: hardware, free disk, tools on PATH, local services."""
    disk = shutil.disk_usage(root.anchor or root)
    release = platform.release()
    if sys.platform == "win32" and release == "10" and int(platform.version().split(".")[-1] or 0) >= 22000:
        release = "11"  # Python reports Windows 11 as release 10
    return {
        "os": f"{platform.system()} {release}",
        "platform": sys.platform,
        "cpu": _cpu_name(),
        "cores": os.cpu_count() or 1,
        "ram_gb": _ram_gb(),
        "gpu": _gpu(),
        "disk_free_gb": round(disk.free / GB, 1),
        "python": platform.python_version(),
        "services": {
            "ollama": _http_ok("http://127.0.0.1:11434/api/version"),
            "comfyui": _http_ok("http://127.0.0.1:8188/system_stats"),
            "ace_step": _http_ok("http://127.0.0.1:8001/health"),
        },
        "ollama_models": _ollama_models(),
    }


# ---------------------------------------------------------------- catalog and plan

def _expand(text: str, ctx: dict[str, str]) -> str:
    for key, value in ctx.items():
        text = text.replace("{" + key + "}", value)
    return os.path.expandvars(os.path.expanduser(text))


def context(root: Path, catalog: dict[str, Any], tools_dir: Path | None = None) -> dict[str, str]:
    """Placeholders for catalog paths. Catalog 'paths' are defaults; same-named env vars win."""
    local = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
    ctx = {
        "root": str(root),
        "python": sys.executable,
        "tools": str(tools_dir or Path(local) / "Programs"),
        "localappdata": local,
    }
    for key, default in (catalog.get("paths") or {}).items():
        ctx[key] = os.environ.get(key.upper()) or _expand(default, ctx)
    return ctx


def fits(req: dict[str, Any], hw: dict[str, Any]) -> tuple[bool, str]:
    gpu = hw["gpu"]
    if req.get("platforms") and hw["platform"] not in req["platforms"]:
        return False, "друга операционна система"
    if req.get("nvidia") and gpu["vendor"] != "nvidia":
        return False, "нужна е NVIDIA видеокарта"
    if gpu["vram_gb"] + 0.2 < req.get("vram_gb", 0):
        return False, f"нужни са {req['vram_gb']} GB видео памет, има {gpu['vram_gb']}"
    if hw["ram_gb"] + 0.5 < req.get("ram_gb", 0):
        return False, f"нужни са {req['ram_gb']} GB RAM, има {hw['ram_gb']}"
    return True, ""


def is_present(item: dict[str, Any], hw: dict[str, Any], ctx: dict[str, str]) -> bool:
    check = item.get("check") or {}
    if "command" in check and not shutil.which(check["command"]):
        return False
    if "ollama" in check:
        want = check["ollama"]
        names = hw.get("ollama_models", [])
        if not any(n == want or n == want + ":latest" or n.split(":")[0] == want and ":" not in want for n in names):
            return False
    if "path" in check and not Path(_expand(check["path"], ctx)).exists():
        return False
    if "env" in check and not env_value(check["env"], ctx):
        return False
    if "python_module" in check:
        code = f"import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('{check['python_module']}') else 1)"
        if subprocess.run([sys.executable, "-c", code], capture_output=True).returncode != 0:
            return False
    return bool(check)


def env_value(key: str, ctx: dict[str, str]) -> str:
    """A setting from the environment or the app's .env file (empty when unset)."""
    if os.environ.get(key, "").strip():
        return os.environ[key].strip()
    env_file = Path(ctx.get("env_file", ""))
    if ctx.get("env_file") and env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == key:
                return value.strip()
    return ""


def make_plan(catalog: dict[str, Any], hw: dict[str, Any], ctx: dict[str, str],
              only: set[str] | None = None) -> list[dict[str, Any]]:
    """One step per chosen item. 'best' categories get the highest-scoring item that fits."""
    plan: list[dict[str, Any]] = []
    for cat in catalog["categories"]:
        if only and cat["id"] not in only:
            continue
        items = sorted(cat["items"], key=lambda i: -i.get("score", 0))
        chosen: list[dict[str, Any]] = []
        skipped: list[str] = []
        for item in items:
            ok, why = fits(item.get("requires", {}), hw)
            if not ok:
                skipped.append(f"{item['name']}: {why}")
                continue
            chosen.append(item)
            if cat.get("pick", "best") == "best":
                break
        if not chosen:
            plan.append({"category": cat["id"], "label": cat["label"], "item": None,
                         "status": "none", "note": cat.get("fallback", "няма подходящ локален инструмент"),
                         "skipped": skipped})
            continue
        for item in chosen:
            present = is_present(item, hw, ctx)
            plan.append({"category": cat["id"], "label": cat["label"], "item": item,
                         "status": "present" if present else "install",
                         "size_gb": 0 if present else item.get("size_gb", 0),
                         "note": item.get("why", ""), "skipped": skipped})
    free = hw["disk_free_gb"] - 10  # keep 10 GB spare
    for step in plan:
        if step["status"] != "install":
            continue
        if step["size_gb"] > free:
            step["status"] = "no_space"
        else:
            free -= step["size_gb"]
    return plan


# ---------------------------------------------------------------- install

def _download(url: str, dest: Path, log: Callable[[str], None]) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    have = part.stat().st_size if part.exists() else 0
    req = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
    with urllib.request.urlopen(req, timeout=60) as resp, open(part, "ab" if have else "wb") as fh:  # noqa: S310
        if have and resp.status != 206:
            fh.seek(0)
            fh.truncate()
            have = 0
        total = int(resp.headers.get("Content-Length") or 0) + have
        done, last = have, -1
        while chunk := resp.read(1 << 20):
            fh.write(chunk)
            done += len(chunk)
            pct = int(done * 100 / total) if total else 0
            if pct // 10 != last:
                last = pct // 10
                log(f"    {dest.name}: {pct}% ({done / GB:.1f} GB)")
    part.replace(dest)


def install(item: dict[str, Any], ctx: dict[str, str], log: Callable[[str], None],
            runner: Callable[..., int] | None = None) -> bool:
    ok = _install(item, ctx, log, runner)
    for f in item["install"].get("write", []) if ok else []:  # e.g. a start script tuned to this GPU
        path = Path(_expand(f["path"], ctx))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_expand(f["text"], ctx), encoding="utf-8")
        log(f"    записан {path}")
    return ok


def _install(item: dict[str, Any], ctx: dict[str, str], log: Callable[[str], None],
             runner: Callable[..., int] | None = None) -> bool:
    run = runner or (lambda cmd, cwd=None: subprocess.call(cmd, cwd=cwd, shell=isinstance(cmd, str)))
    how = item["install"]
    kind = how["kind"]
    if kind == "manual":
        log(f"    Ръчно: {how['text']}  {how.get('url', '')}")
        return False
    if kind == "secret":
        # Opt-in cloud service: ask for its key without echoing it; Enter skips it.
        if not sys.stdin or not sys.stdin.isatty():
            log(f"    Пропуснато: {how['text']}")
            return False
        import getpass

        log(f"    {how['text']}")
        value = getpass.getpass("    Ключ (Enter = пропусни): ").strip()
        if not value:
            log("    Пропуснато.")
            return False
        apply_env(Path(ctx["env_file"]), {how["env"]: value})
        log(f"    Ключът е записан в {ctx['env_file']} ({how['env']}).")
        return True
    if kind == "winget":
        if not shutil.which("winget"):
            log("    winget липсва; инсталирай ръчно: " + how.get("url", item["name"]))
            return False
        return run(["winget", "install", "--id", how["id"], "-e", "--silent",
                    "--accept-package-agreements", "--accept-source-agreements"]) == 0
    if kind == "ollama":
        exe = shutil.which("ollama") or _expand("{localappdata}/Programs/Ollama/ollama.exe", ctx)
        if not Path(exe).exists() and not shutil.which("ollama"):
            log("    Ollama още не е инсталиран; пусни настройката отново след него.")
            return False
        return run([exe, "pull", how["model"]]) == 0
    if kind == "pip":
        return run([sys.executable, "-m", "pip", "install", *how["packages"]]) == 0
    if kind == "download":
        for f in how["files"]:
            dest = Path(_expand(f["dest"], ctx))
            if dest.exists():
                continue
            log(f"    сваляне {f['url'].rsplit('/', 1)[-1]}")
            if "extract_to" not in f:
                _download(f["url"], dest, log)
                continue
            archive = Path(_expand(f["extract_to"], ctx)) / f["url"].rsplit("/", 1)[-1]
            _download(f["url"], archive, log)
            log(f"    разархивиране в {archive.parent}")
            if run(["tar", "-xf", str(archive), "-C", str(archive.parent)]) != 0:
                return False
            archive.unlink(missing_ok=True)
        return True
    if kind == "git":
        dest = Path(_expand(how["dest"], ctx))
        if not dest.exists():
            if not shutil.which("git"):
                log("    git липсва; пусни настройката отново след него.")
                return False
            if run(["git", "clone", "--depth", "1", how["url"], str(dest)]) != 0:
                return False
        for cmd in how.get("setup", []):
            if run(_expand(cmd, {**ctx, "dir": str(dest)}), cwd=str(dest)) != 0:
                return False
        return True
    log(f"    непознат вид инсталация: {kind}")
    return False


def apply_env(env_file: Path, values: dict[str, str]) -> None:
    """Set KEY=VALUE lines in a .env file, keeping everything else as it is."""
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    left = dict(values)
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip().lstrip("# ").strip()
        if key in left and ("=" in line):
            lines[i] = f"{key}={left.pop(key)}"
    lines += [f"{k}={v}" for k, v in left.items()]
    env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- report and main

ICON = {"present": "✓ вече има", "install": "+ ще инсталира", "none": "– пропуска",
        "no_space": "! няма място"}


def describe(hw: dict[str, Any], plan: list[dict[str, Any]], title: str) -> str:
    g = hw["gpu"]
    gpu = f"{g['name']} ({g['vram_gb']} GB)" if g["vendor"] != "none" else "няма"
    out = [f"\n=== {title}: първоначална настройка ===",
           f"Система: {hw['os']} · {hw['cpu']} · {hw['cores']} ядра · RAM {hw['ram_gb']} GB",
           f"Видеокарта: {gpu} · свободно място {hw['disk_free_gb']} GB", ""]
    for step in plan:
        name = step["item"]["name"] if step["item"] else ""
        size = f" (~{step['size_gb']} GB)" if step.get("size_gb") else ""
        out.append(f"[{step['label']}] {ICON[step['status']]}: {name}{size}")
        if step["note"]:
            out.append(f"    {step['note']}")
    total = sum(s.get("size_gb", 0) for s in plan if s["status"] == "install")
    out.append(f"\nОбщо за сваляне: ~{round(total, 1)} GB")
    return "\n".join(out)


def _save_state(path: Path, catalog: dict[str, Any], hw: dict[str, Any], results: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "done_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "catalog_version": catalog.get("version"), "probe": hw, "results": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def run_onboarding(argv: list[str] | None, *, root: Path, catalog_path: Path, state_path: Path,
                   env_file: Path, title: str,
                   after_env: Callable[[dict[str, str]], None] | None = None) -> int:
    """`after_env` runs after settings were written, e.g. to drop older values saved by the app's
    own settings screen that would otherwise keep overriding the new .env values."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass
    p = argparse.ArgumentParser(prog="onboarding", description=f"{title}: check the machine and install the best local tools")
    p.add_argument("--dry-run", action="store_true", help="show the plan, install nothing")
    p.add_argument("--yes", action="store_true", help="install without asking")
    p.add_argument("--json", action="store_true", help="print probe and plan as JSON")
    p.add_argument("--only", help="comma-separated categories, e.g. llm,image")
    p.add_argument("--first-run", action="store_true", help="do nothing if setup already ran")
    p.add_argument("--tools-dir", help="where cloned engines go (default %%LOCALAPPDATA%%\\Programs)")
    args = p.parse_args(argv)

    if args.first_run and state_path.exists():
        return 0
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    hw = probe(root)
    ctx = context(root, catalog, Path(args.tools_dir) if args.tools_dir else None)
    ctx["env_file"] = str(env_file)
    for key in catalog.get("paths") or {}:  # a folder pinned in the app's .env wins over the default
        pinned = env_value(key.upper(), ctx)
        if pinned:
            ctx[key] = _expand(pinned, ctx)
    only = set(args.only.split(",")) if args.only else None
    plan = make_plan(catalog, hw, ctx, only)

    if args.json:
        print(json.dumps({"probe": hw, "plan": [
            {k: (v["id"] if k == "item" and v else v) for k, v in s.items()} for s in plan]},
            ensure_ascii=False, indent=2))
        return 0
    print(describe(hw, plan, title))
    todo = [s for s in plan if s["status"] == "install"]
    if args.dry_run:
        return 0
    if todo and not args.yes:
        if not sys.stdin or not sys.stdin.isatty():
            print("\nНяма въпрос към човек (не е интерактивно). Пусни с --yes, за да инсталира.")
            return 0
        if input("\nДа инсталирам ли това? [Д/н] ").strip().lower() not in ("", "д", "да", "y", "yes", "j", "ja"):
            print("Нищо не е инсталирано. По-късно: onboard (без --first-run).")
            _save_state(state_path, catalog, hw, {"declined": "yes"})
            return 0

    results: dict[str, str] = {}
    env: dict[str, str] = {}
    for step in plan:
        item = step["item"]
        if not item:
            continue
        ok = step["status"] == "present"
        if step["status"] == "install":
            print(f"\n→ {item['name']}")
            try:
                ok = install(item, ctx, print)
            except Exception as exc:  # noqa: BLE001 - one failed tool must not stop the rest
                print(f"    грешка: {exc}")
                ok = False
        results[item["id"]] = "ok" if ok else "failed"
        if ok:
            env.update({k: _expand(str(v), ctx) for k, v in item.get("env", {}).items()})
    if env:
        apply_env(env_file, env)
        print(f"\nНастройки записани в {env_file}: {', '.join(env)}")
        if after_env:
            after_env(env)
    _save_state(state_path, catalog, hw, results)
    failed = [k for k, v in results.items() if v != "ok"]
    print("\nГотово." if not failed else f"\nГотово, но не се инсталираха: {', '.join(failed)}. Пусни отново, за да опиташ пак.")
    return 0


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[1]
    data = Path(os.environ.get("ATELIER_DATA_DIR", root / "data"))
    return run_onboarding(argv, root=root, catalog_path=root / "config" / "local-tools.json",
                          state_path=data / "onboarding.json", env_file=root / ".env", title="Atelier")


if __name__ == "__main__":
    raise SystemExit(main())
