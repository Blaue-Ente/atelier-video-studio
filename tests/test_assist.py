import pytest
from pydantic import BaseModel

from app.assist.client import suggest
from app.assist.field_help import load_field_help
from app.errors import ValidationFailed
from app.llm import JsonLLM
from app.settings_store import AppSettings


class _Suggest(BaseModel):
    text: str


class _FakeLLM(JsonLLM):
    def __init__(self, reply):
        self.reply = reply

    async def complete(self, **kw):
        return (_Suggest.model_validate(self.reply) if self.reply else None), ("ok" if self.reply else "bad")


def test_defaults_are_off_and_local():
    s = AppSettings()
    assert s.ai_assist_enabled is False
    assert s.assist_model == "ollama:qwen2.5:7b"


def test_old_settings_keep_safe_defaults():
    s = AppSettings.from_dict({"default_provider": "openrouter"})
    assert s.ai_assist_enabled is False


def test_field_help_covers_prompt_field():
    helps = load_field_help()
    assert "prompt" in helps and helps["prompt"].meaning


@pytest.mark.asyncio
async def test_suggest_returns_text():
    out = await suggest("prompt", "a cat", {}, model="ollama:qwen2.5:7b", llm=_FakeLLM({"text": "a cat on a rooftop at dusk"}))
    assert out == "a cat on a rooftop at dusk"


@pytest.mark.asyncio
async def test_bad_json_raises_clear_error():
    with pytest.raises(ValidationFailed):
        await suggest("prompt", "a cat", {}, model="ollama:qwen2.5:7b", llm=_FakeLLM(None))
