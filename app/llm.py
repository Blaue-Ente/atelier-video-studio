from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Awaitable

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.errors import MissingApiKey, ProviderError, ValidationFailed
from app.secrets import SecretStore

DEFAULT_STORYBOARD_MODEL = "x-ai/grok-4-fast"
DEFAULT_VISION_MODEL = "x-ai/grok-2-vision-1212"

# Local models served by Ollama. Use a model string such as "ollama:qwen2.5:7b".
OLLAMA_PREFIX = "ollama:"
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"


def ollama_base_url() -> str:
    return (os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_HOST).strip().rstrip("/")


def is_ollama_model(model: str) -> bool:
    return (model or "").strip().startswith(OLLAMA_PREFIX)

ChatFn = Callable[..., Awaitable[str]]


class BeatLLM(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    text: str = ""
    key_visual: str = ""
    shot_type: str = "medium"
    subject: list[str] = Field(default_factory=list)
    location_id: str | None = None
    prompt: str = ""
    motion: str = "push_in"
    transition_in: str = "cut"
    overlay: dict | None = None
    sfx: list[dict] = Field(default_factory=list)
    music_cue: str | None = None
    reuse_of: str | None = None
    is_hook: bool = False


class StoryboardLLM(BaseModel):
    model_config = ConfigDict(extra="ignore")
    beats: list[BeatLLM]
    bible: dict | None = None


class HookVariantLLM(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str = "in_medias_res"
    text: str
    pivot: str = ""
    frame1_prompt: str = ""
    sfx: list[dict] = Field(default_factory=list)


class HookLLM(BaseModel):
    model_config = ConfigDict(extra="ignore")
    variants: list[HookVariantLLM]


class MatchLLM(BaseModel):
    model_config = ConfigDict(extra="ignore")
    match: float = 3
    identity_ok: bool = True
    has_text: bool = False
    note: str = ""


class JsonLLM:
    """OpenRouter chat completions that must return JSON. Never logs Authorization."""

    def __init__(self, secrets: SecretStore, *, chat_fn: ChatFn | None = None, transport=None) -> None:
        self.secrets = secrets
        self.chat_fn = chat_fn
        self._transport = transport

    async def complete(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema: type[BaseModel],
        images: list[str] | None = None,
        temperature: float = 0.3,
        retries: int = 1,
    ) -> tuple[BaseModel | None, str]:
        last = "empty"
        for _attempt in range(max(1, retries + 1)):
            try:
                raw = await self._once(
                    model=model,
                    system=system,
                    user=user,
                    images=images,
                    temperature=temperature,
                )
                last = raw
                data = parse_json_object(raw)
                return schema.model_validate(data), "ok"
            except (ValidationError, ValidationFailed, json.JSONDecodeError) as exc:
                last = str(exc)
                continue
            except MissingApiKey:
                raise
            except ProviderError:
                raise
        return None, last

    async def _once(
        self,
        *,
        model: str,
        system: str,
        user: str,
        images: list[str] | None,
        temperature: float,
    ) -> str:
        if self.chat_fn:
            return await self.chat_fn(system=system, user=user, model=model, images=images)
        if is_ollama_model(model):
            return await self._ollama_once(
                model=model.strip()[len(OLLAMA_PREFIX):],
                system=system,
                user=user,
                images=images,
                temperature=temperature,
            )
        key = self.secrets.get("openrouter")
        if not key:
            raise MissingApiKey("openrouter")
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://127.0.0.1",
            "X-Title": "Atelier Storyboard",
        }
        user_content: Any = user
        if images:
            parts: list[dict[str, Any]] = [{"type": "text", "text": user}]
            for url in images:
                if url:
                    parts.append({"type": "image_url", "image_url": {"url": url}})
            user_content = parts
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=90.0) as client:
                response = await client.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers=headers,
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise ProviderError("OpenRouter request failed.", status_code=502, kind="provider") from exc
        if response.status_code >= 400:
            raise ProviderError(
                f"OpenRouter JSON call failed (HTTP {response.status_code}).",
                status_code=response.status_code,
                kind="provider",
            )
        data = response.json()
        return str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")

    async def _ollama_once(
        self,
        *,
        model: str,
        system: str,
        user: str,
        images: list[str] | None,
        temperature: float,
    ) -> str:
        """Local Ollama /api/chat with JSON output. No API key; nothing leaves this machine."""
        message: dict[str, Any] = {"role": "user", "content": user}
        if images:
            encoded: list[str] = []
            for url in images:
                if not url:
                    continue
                if not url.startswith("data:") or ";base64," not in url:
                    raise ProviderError(
                        "Ollama vision needs images embedded as base64 data URLs.",
                        status_code=400,
                        kind="provider",
                    )
                encoded.append(url.split(";base64,", 1)[1])
            if encoded:
                message["images"] = encoded
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": system}, message],
            "stream": False,
            "format": "json",
            "options": {"temperature": temperature, "num_ctx": ollama_context(system, user)},
        }
        try:
            # Local CPU/low-VRAM generation can take minutes per call.
            async with httpx.AsyncClient(transport=self._transport, timeout=600.0) as client:
                response = await client.post(f"{ollama_base_url()}/api/chat", json=payload)
        except httpx.HTTPError as exc:
            raise ProviderError(
                "Ollama is not reachable. Start it (ollama serve) or set OLLAMA_HOST.",
                status_code=502,
                kind="provider",
            ) from exc
        if response.status_code >= 400:
            detail = ""
            try:
                detail = str(response.json().get("error") or "")
            except ValueError:
                pass
            raise ProviderError(
                f"Ollama JSON call failed (HTTP {response.status_code}). {detail}".strip(),
                status_code=response.status_code,
                kind="provider",
            )
        data = response.json()
        return str((data.get("message") or {}).get("content") or "")


OLLAMA_MIN_CONTEXT = 8192
OLLAMA_MAX_CONTEXT = 32768
OLLAMA_ANSWER_TOKENS = 6144


def ollama_context(system: str, user: str) -> int:
    """Context window for one Ollama call: the prompt plus room for the answer.

    Ollama's default window (2-4k tokens) silently drops the start of long prompts, so the
    instructions vanish. About 3 characters per token is a safe estimate for English and
    Cyrillic text; the window is rounded up to 2k and capped to keep memory use bounded.
    """
    prompt = (len(system or "") + len(user or "")) // 3
    wanted = prompt + OLLAMA_ANSWER_TOKENS
    wanted = -(-wanted // 2048) * 2048
    return max(OLLAMA_MIN_CONTEXT, min(OLLAMA_MAX_CONTEXT, wanted))


def parse_json_object(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
        if isinstance(data, list):
            return {"beats": data, "variants": data}
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        raise ValidationFailed("The model did not return JSON.")
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValidationFailed("The model did not return a JSON object.")
    return data
