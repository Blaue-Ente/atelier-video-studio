from __future__ import annotations

import json
import re
from typing import Any, Callable, Awaitable

import httpx

from app.errors import MissingApiKey, ProviderError, ValidationFailed
from app.secrets import SecretStore

PolishFn = Callable[[str, str], Awaitable[dict[str, Any]]]

SYSTEM = """You are a YouTube episode editor for a 10–12 minute 16:9 show.
Split the script into scenes (paragraphs / shot changes). For each scene return:
title, text (narration), shot_prompt (image prompt that keeps character/style consistency).
Also propose a YouTube title and description.
Return ONLY JSON: {"title": "...", "description": "...", "scenes": [{"title":"...","text":"...","shot_prompt":"..."}]}
"""


class PolishHelper:
    def __init__(self, secrets: SecretStore, *, polish_fn: PolishFn | None = None, transport=None) -> None:
        self.secrets = secrets
        self.polish_fn = polish_fn
        self._transport = transport

    async def suggest(self, script: str, *, model: str) -> dict[str, Any]:
        body = (script or "").strip()
        if not body:
            raise ValidationFailed("Nothing to polish — paste a script first.")
        model_id = (model or "").strip()
        if not model_id:
            raise ValidationFailed("Pick an OpenRouter text model for AI polish.")
        if self.polish_fn:
            return _normalize(await self.polish_fn(body, model_id))
        key = self.secrets.get("openrouter")
        if not key:
            raise MissingApiKey("openrouter")
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://127.0.0.1",
            "X-Title": "Atelier Montage Polish",
        }
        from app.llm import RETIRED_MODELS

        payload = {
            "model": RETIRED_MODELS.get(model_id, model_id),
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": body},
            ],
            "temperature": 0.4,
        }
        async with httpx.AsyncClient(transport=self._transport, timeout=90.0) as client:
            response = await client.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=payload)
        if response.status_code >= 400:
            raise ProviderError(
                f"OpenRouter polish failed (HTTP {response.status_code}).",
                status_code=response.status_code,
                kind="provider",
            )
        data = response.json()
        text = (
            ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
            or ""
        )
        return _normalize(_parse_json_object(text))


def _parse_json_object(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        raise ValidationFailed("The polish model did not return JSON.")
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValidationFailed("The polish model did not return a JSON object.")
    return data


def _normalize(data: dict[str, Any]) -> dict[str, Any]:
    scenes = []
    for index, item in enumerate(data.get("scenes") or [], start=1):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        scenes.append(
            {
                "id": f"s{index:02d}",
                "title": str(item.get("title") or f"Scene {index}"),
                "text": text,
                "shot_prompt": str(item.get("shot_prompt") or text[:180]),
            }
        )
    return {
        "title": str(data.get("title") or "").strip(),
        "description": str(data.get("description") or "").strip(),
        "scenes": scenes,
    }
