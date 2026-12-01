import json
from pathlib import Path

from app import onboarding as ob

ROOT = Path(__file__).resolve().parents[1]


def hw(vram=4.0, ram=16.0, vendor="nvidia", disk=400.0, models=()):
    return {"platform": "win32", "ram_gb": ram, "disk_free_gb": disk, "ollama_models": list(models),
            "gpu": {"vendor": vendor, "name": "GPU", "vram_gb": vram}}


def catalog():
    return json.loads((ROOT / "config" / "local-tools.json").read_text(encoding="utf-8"))


def ctx(tmp_path):
    return ob.context(tmp_path, catalog())


def picked(plan, category):
    return [s["item"]["id"] for s in plan if s["category"] == category and s["item"]]


def test_fits_checks_gpu_vram_and_ram():
    assert ob.fits({"nvidia": True}, hw(vendor="none"))[0] is False
    assert ob.fits({"vram_gb": 8}, hw(vram=4))[0] is False
    assert ob.fits({"ram_gb": 32}, hw(ram=16))[0] is False
    assert ob.fits({"vram_gb": 4, "ram_gb": 16}, hw(vram=4, ram=15.7))[0] is True


def test_small_laptop_gets_small_models_and_no_local_video(tmp_path):
    plan = ob.make_plan(catalog(), hw(vram=4, ram=16), ctx(tmp_path))
    assert picked(plan, "llm") == ["qwen3-4b"]
    assert picked(plan, "image") == ["flux2-klein-4b"]
    assert [s["status"] for s in plan if s["category"] == "video"] == ["none"]


def test_big_gpu_gets_bigger_models_and_local_video(tmp_path):
    plan = ob.make_plan(catalog(), hw(vram=16, ram=64), ctx(tmp_path))
    assert picked(plan, "llm") == ["qwen3-14b"]
    assert picked(plan, "image") == ["flux2-klein-4b-full"]
    assert picked(plan, "video") == ["wan22-5b"]


def test_no_gpu_falls_back_to_cloud_for_images(tmp_path):
    plan = ob.make_plan(catalog(), hw(vram=0, vendor="none", ram=8), ctx(tmp_path))
    assert picked(plan, "llm") == ["qwen3-1.7b"]
    assert [s["status"] for s in plan if s["category"] == "image"] == ["none"]


def test_installed_ollama_model_counts_as_present(tmp_path):
    plan = ob.make_plan(catalog(), hw(models=["qwen3:4b"]), ctx(tmp_path), only={"llm"})
    assert plan[0]["status"] == "present"


def test_not_enough_disk_marks_no_space(tmp_path):
    plan = ob.make_plan(catalog(), hw(vram=16, ram=64, disk=20), ctx(tmp_path), only={"video"})
    assert plan[0]["status"] == "no_space"


def test_install_commands(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(ob.shutil, "which", lambda name: name)
    run = lambda cmd, cwd=None: calls.append(cmd) or 0  # noqa: E731
    c = ctx(tmp_path)
    assert ob.install({"name": "x", "install": {"kind": "winget", "id": "Ollama.Ollama"}}, c, print, run)
    assert ob.install({"name": "x", "install": {"kind": "ollama", "model": "qwen3:4b"}}, c, print, run)
    assert ob.install({"name": "x", "install": {"kind": "git", "url": "https://example.com/r.git",
                                                "dest": "{tools}/R", "setup": ["echo {dir}"]}}, c, print, run)
    assert calls[0][:4] == ["winget", "install", "--id", "Ollama.Ollama"]
    assert calls[1][-2:] == ["pull", "qwen3:4b"]
    assert calls[2][:2] == ["git", "clone"]
    assert calls[3].startswith("echo ") and calls[3].endswith("R")
    assert not ob.install({"name": "x", "install": {"kind": "manual", "text": "do it"}}, c, print, run)


def test_apply_env_updates_and_appends(tmp_path):
    env = tmp_path / ".env"
    env.write_text("A=1\n# COMFYUI_HOST=http://old\nB=2\n", encoding="utf-8")
    ob.apply_env(env, {"COMFYUI_HOST": "http://127.0.0.1:8188", "NEW": "x"})
    assert env.read_text(encoding="utf-8").splitlines() == ["A=1", "COMFYUI_HOST=http://127.0.0.1:8188", "B=2", "NEW=x"]


def test_first_run_skips_when_done(tmp_path, monkeypatch):
    state = tmp_path / "onboarding.json"
    state.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ob, "probe", lambda root: (_ for _ in ()).throw(AssertionError("probed")))
    assert ob.run_onboarding(["--first-run"], root=tmp_path, catalog_path=ROOT / "config" / "local-tools.json",
                             state_path=state, env_file=tmp_path / ".env", title="T") == 0


def test_dry_run_installs_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ob, "probe", lambda root: {**hw(), "os": "Windows", "cpu": "cpu", "cores": 8})
    monkeypatch.setattr(ob, "install", lambda *a, **k: (_ for _ in ()).throw(AssertionError("installed")))
    state = tmp_path / "onboarding.json"
    assert ob.run_onboarding(["--dry-run"], root=tmp_path, catalog_path=ROOT / "config" / "local-tools.json",
                             state_path=state, env_file=tmp_path / ".env", title="T") == 0
    assert "Qwen3 4B" in capsys.readouterr().out
    assert not state.exists()


def test_env_check_reads_env_file_and_secret_skips_without_terminal(tmp_path, monkeypatch):
    monkeypatch.delenv("CUSTOM_LLM_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    c = {"env_file": str(env_file)}
    item = {"id": "x", "name": "x", "check": {"env": "CUSTOM_LLM_API_KEY"},
            "install": {"kind": "secret", "env": "CUSTOM_LLM_API_KEY", "text": "key"}}
    assert ob.is_present(item, {}, c) is False
    monkeypatch.setattr("sys.stdin", None)
    assert ob.install(item, c, lambda _m: None) is False
    env_file.write_text("CUSTOM_LLM_API_KEY=abc\n", encoding="utf-8")
    assert ob.is_present(item, {}, c) is True


def test_cloud_llm_is_offered_on_any_machine(tmp_path):
    plan = ob.make_plan(catalog(), hw(vram=0, ram=8, vendor="none"), ctx(tmp_path), {"cloud_llm"})
    assert picked(plan, "cloud_llm") == ["bggpt-27b-modal"]
