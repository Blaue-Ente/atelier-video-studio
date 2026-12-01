from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from app.assist.field_help import load_field_help
from app.errors import ValidationFailed
from app.llm import JsonLLM


class _Suggestion(BaseModel):
    text: str


def require_assist(enabled: bool, model: str) -> None:
    """AI help is opt-in, and a model name that is neither local nor a clear cloud id must not reach the cloud."""
    if not enabled:
        raise ValidationFailed("AI помощта е изключена. Включи я от Settings.")
    name = (model or "").strip()
    if not (name.startswith(("ollama:", "custom:")) or "/" in name):
        raise ValidationFailed(
            "Помощният модел трябва да започва с „ollama:“ (локален), „custom:“ (собствен endpoint) "
            "или да е облачен модел във вида vendor/model."
        )


def _system_prompt(field_key: str) -> str:
    help_ = load_field_help().get(field_key)
    if help_ is None:
        raise ValidationFailed(f"Няма помощен текст за полето '{field_key}'.")
    return (
        "Ти помагаш на потребител, който попълва поле в приложение за видео продукция. "
        f"Поле: {help_.label}. Смисъл: {help_.meaning} Ограничения: {help_.limits} "
        'Върни САМО JSON обект: {"text": "<предложеният текст>"}.'
    )


async def suggest(
    field_key: str,
    current_text: str,
    context: dict[str, Any],
    *,
    model: str,
    llm: JsonLLM,
) -> str:
    user = f"Текущ текст: {current_text!r}\nКонтекст: {context}"
    parsed, _status = await llm.complete(
        model=model,
        system=_system_prompt(field_key),
        user=user,
        schema=_Suggestion,
        retries=1,
    )
    if parsed is None:
        raise ValidationFailed("AI помощта не върна валиден отговор. Опитай пак или смени помощния модел.")
    return parsed.text
