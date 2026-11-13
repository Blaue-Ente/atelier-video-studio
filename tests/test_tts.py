from __future__ import annotations

from pathlib import Path

from app.scriptsplit import split_script
from app.tts.registry import TTSRegistry
from app.tts.timestamps import estimate_word_times, timestamps_to_srt, write_srt
from app.wavutil import wav_duration, write_silence_wav


def test_script_split_headings_and_paragraphs():
    scenes = split_script(
        """# Alley
Rain needles the brick. Mira waits under the awning.

## Dispatch
The radio clicks. A job uptown, cash only.

---

Scene: River
Black water, one sodium lamp.
"""
    )
    assert [s.title for s in scenes] == ["Alley", "Dispatch", "River"]
    assert "awning" in scenes[0].text
    assert scenes[2].id == "s03"

    paras = split_script("First paragraph is long enough to stand alone.\n\nSecond paragraph also has enough words.\n\nTiny.\n")
    assert len(paras) >= 2
    assert paras[0].id == "s01"


def test_srt_from_estimated_timestamps():
    stamps = estimate_word_times("Hello world from Atelier studio.", 2.4)
    srt = timestamps_to_srt(stamps)
    assert "00:00:00,000" in srt
    assert "Hello" in srt
    assert "-->" in srt


def test_tts_engines_report_not_installed(runtime):
    listed = runtime.tts.list_public()
    ids = {item["id"] for item in listed}
    assert {"kokoro", "piper", "vibevoice", "elevenlabs"} <= ids
    kokoro = next(item for item in listed if item["id"] == "kokoro")
    assert kokoro["installed"] is False
    assert "pip install" in kokoro["install_hint"]["linux"]
    vibe = next(item for item in listed if item["id"] == "vibevoice")
    assert vibe["unverified"] is True
    eleven = next(item for item in listed if item["id"] == "elevenlabs")
    assert eleven["has_key"] is False
    assert "ELEVENLABS" in eleven["install_hint"]["linux"] or "Settings" in eleven["install_hint"]["linux"]


def test_narration_cache(montage_runtime, fake_tts):
    text = "Rain on the café window at night, neon in the puddles."
    first = montage_runtime.montage.narration.narrate_text(text, engine_id="kokoro", voice="am_michael")
    second = montage_runtime.montage.narration.narrate_text(text, engine_id="kokoro", voice="am_michael")
    assert first.cached is False
    assert second.cached is True
    assert first.path == second.path
    assert fake_tts.calls.count(text) == 1
    assert wav_duration(first.path) > 0.5
    assert first.timestamps


def test_write_silence_and_srt(tmp_path):
    wav = write_silence_wav(tmp_path / "a.wav", 1.2)
    assert wav_duration(wav) == 1.2
    path = write_srt(tmp_path / "a.srt", estimate_word_times("One two three.", 1.2))
    assert path.read_text(encoding="utf-8").startswith("1\n")


def test_tts_registry_unknown_engine(runtime):
    from app.errors import ValidationFailed

    registry = TTSRegistry(runtime.secrets)
    try:
        registry.require_ready("does-not-exist")
        assert False, "should have failed"
    except ValidationFailed as exc:
        assert "Unknown TTS engine" in exc.message
