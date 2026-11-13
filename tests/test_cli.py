import pytest

from app.cli import main


def test_no_args_prints_help(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "generate" in out
    assert "image" in out
    assert "narrate" in out
    assert "render" in out
    assert "serve" in out
    assert "bench-i2v" in out


def test_generate_requires_model():
    with pytest.raises(SystemExit):
        main(["generate", "--prompt", "x"])
