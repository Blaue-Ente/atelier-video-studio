from __future__ import annotations

from pathlib import Path

from app.scriptsplit import split_script
from app.tts.registry import TTSRegistry
from app.tts.timestamps import estimate_word_times, timestamps_to_srt, write_srt
from app.wavutil import wav_duration, write_silence_wav


def test_script_split_headings_and_paragraphs():
    scenes = split_script(
        """# Night Shift — episode 12

Character: EJ Bailey

## Alley
Rain needles the brick. EJ Bailey waits under the awning.

## Dispatch
The radio clicks. A job uptown, cash only.

---

Scene: River
Black water, one sodium lamp.
"""
    )
    assert [s.title for s in scenes] == ["Alley", "Dispatch", "River"]
    assert [s.id for s in scenes] == ["s01", "s02", "s03"]
    assert "awning" in scenes[0].text
    assert scenes[0].id == "s01"

    titled = split_script("# Title Only\n\nCharacter: EJ Bailey\n")
    assert titled == []

    paras = split_script("First paragraph is long enough to stand alone.\n\nSecond paragraph also has enough words.\n\nTiny.\n")
    assert len(paras) >= 2
    assert paras[0].id == "s01"


def test_srt_from_estimated_timestamps():
    stamps = estimate_word_times("Hello world from Atelier studio.", 2.4)
    srt = timestamps_to_srt(stamps)
    assert "00:00:00,000" in srt
    assert "Hello" in srt
    assert "-->" in srt


def test_tts_engines_report_not_installed(runtime, monkeypatch):
    monkeypatch.setattr("app.tts.kokoro_engine.KokoroEngine.installed", lambda self: False)
    monkeypatch.setattr("app.tts.piper_engine.PiperEngine.installed", lambda self: False)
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
    first = montage_runtime.montage.narration.narrate_text(text, engine_id="kokoro", voice="am_fenrir")
    second = montage_runtime.montage.narration.narrate_text(text, engine_id="kokoro", voice="am_fenrir")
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


def test_defaults_fenrir_and_blocked_piper_ryan(runtime):
    from app.errors import ValidationFailed
    from app.tts.defaults import DEFAULT_VOICE, PIPER_DEFAULT_VOICE, piper_voice_blocked, tts_defaults_public
    from app.tts.piper_engine import PiperEngine

    info = tts_defaults_public()
    assert info["voice"] == "am_fenrir"
    assert info["speed"] == 1.0
    assert DEFAULT_VOICE == "am_fenrir"
    assert PIPER_DEFAULT_VOICE == "en_US-bryce-medium"
    assert piper_voice_blocked("en_US-ryan-medium.onnx")
    assert piper_voice_blocked("/voices/en_US-ryan.onnx")
    assert not piper_voice_blocked("en_US-bryce-medium.onnx")
    kokoro = next(item for item in runtime.tts.list_public() if item["id"] == "kokoro")
    assert kokoro["default_voice"] == "am_fenrir"
    assert "espeak-ng" in kokoro["install_hint"]["linux"]
    vibe = next(item for item in runtime.tts.list_public() if item["id"] == "vibevoice")
    assert vibe["license"] == "research-only"
    assert vibe["needs_gpu"] is True
    assert vibe["max_minutes"] == 10
    assert "research-only license" in vibe["license_note"]
    piper = PiperEngine()
    try:
        piper.synthesize("hello", voice="en_US-ryan-medium", dest=runtime.paths.tts_cache_dir / "blocked.wav")
        assert False, "ryan voice must be rejected"
    except ValidationFailed as exc:
        assert "CC BY-NC-SA" in exc.message
        assert "bryce" in exc.message.lower()


def test_long_scene_is_chunked_for_cpu(montage_runtime, fake_tts):
    from app.scriptsplit import chunk_text_for_cpu

    words = " ".join(f"word{i}." if i % 8 == 0 else f"word{i}" for i in range(200))
    chunks = chunk_text_for_cpu(words, max_words=90)
    assert len(chunks) >= 2
    fake_tts.calls.clear()
    result = montage_runtime.montage.narration.narrate_text(words, engine_id="kokoro", voice="am_fenrir")
    assert result.extra.get("cpu_chunks", 1) >= 2
    assert len(fake_tts.calls) >= 2
    assert result.path.is_file()


def test_h1_title_does_not_consume_s01():
    from pathlib import Path

    sample = (Path(__file__).resolve().parents[1] / "config/samples/ej-bailey-night-shift.md").read_text(
        encoding="utf-8"
    )
    scenes = split_script(sample)
    assert scenes[0].id == "s01"
    assert scenes[0].title == "Alley"
    assert "Night Shift" not in scenes[0].title
    assert all(s.title != "Night Shift — episode 12" for s in scenes)


def test_kokoro_pipeline_cached_per_voice_lang(tmp_path, monkeypatch):
    from app.tts import kokoro_engine as ke

    created: list[str] = []

    class FakePipe:
        def __init__(self, voice: str):
            created.append(voice)

        def __call__(self, text, voice=None, speed=1.0):
            return iter([(None, None, [0.01] * 480)])

    ke._PIPELINES.clear()
    monkeypatch.setattr(ke, "create_kokoro_pipeline", lambda voice: FakePipe(voice))
    monkeypatch.setattr(ke.KokoroEngine, "installed", lambda self: True)
    engine = ke.KokoroEngine()
    engine.synthesize("first scene rain", voice="am_fenrir", dest=tmp_path / "a.wav")
    engine.synthesize("second scene radio", voice="am_fenrir", dest=tmp_path / "b.wav")
    assert created == ["am_fenrir"]
    engine.synthesize("fallback voice", voice="bm_george", dest=tmp_path / "c.wav")
    assert created == ["am_fenrir", "bm_george"]
