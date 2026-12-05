from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Awaitable

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.errors import MissingApiKey, ProviderError, ValidationFailed
from app.secrets import SecretStore

DEFAULT_STORYBOARD_MODEL = "openai/gpt-6-luna"
DEFAULT_VISION_MODEL = "openai/gpt-6-luna"

# OpenRouter ids that were removed from its catalog, and what they now map to. Projects and
# settings saved earlier still name them; sending them would fail with "model not found".
RETIRED_MODELS = {
    "x-ai/grok-4-fast": DEFAULT_STORYBOARD_MODEL,
    "x-ai/grok-2-vision-1212": DEFAULT_VISION_MODEL,
}

# Local models served by Ollama. Use a model string such as "ollama:qwen2.5:7b".
OLLAMA_PREFIX = "ollama:"
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"


OLLAMA_KEEP_ALIVE = "20s"


def ollama_base_url() -> str:
    return (os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_HOST).strip().rstrip("/")


def is_ollama_model(model: str) -> bool:
    return (model or "").strip().startswith(OLLAMA_PREFIX)

# Own OpenAI-compatible endpoint (e.g. vLLM on Modal): "custom:<model>", address in
# CUSTOM_LLM_BASE_URL, key in secrets as "custom-llm" or CUSTOM_LLM_API_KEY.
CUSTOM_PREFIX = "custom:"
# A scale-to-zero GPU endpoint needs ~4 minutes to wake up before the first answer.
CUSTOM_TIMEOUT = 600.0


def custom_base_url() -> str:
    return os.environ.get("CUSTOM_LLM_BASE_URL", "").strip().rstrip("/")


def is_custom_model(model: str) -> bool:
    return (model or "").strip().startswith(CUSTOM_PREFIX)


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
    cast: list[dict] = Field(default_factory=list)
    camera: int | None = None

    # Side fields are often loosely typed by the model (a sentence for sfx, a name for subject).
    # Coerce them instead of rejecting the whole storyboard over a sound-effect note.
    @field_validator("sfx", mode="before")
    @classmethod
    def _sfx_list(cls, value: Any) -> list:
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    @field_validator("subject", mode="before")
    @classmethod
    def _subject_list(cls, value: Any) -> list:
        if isinstance(value, str):
            return [value] if value.strip() else []
        return [str(item) for item in value if item] if isinstance(value, list) else []

    @field_validator("cast", mode="before")
    @classmethod
    def _cast_list(cls, value: Any) -> list:
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    @field_validator("camera", mode="before")
    @classmethod
    def _camera_int(cls, value: Any) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    @field_validator("overlay", mode="before")
    @classmethod
    def _overlay_dict(cls, value: Any) -> dict | None:
        return value if isinstance(value, dict) else None

    @field_validator("location_id", "music_cue", "reuse_of", mode="before")
    @classmethod
    def _optional_text(cls, value: Any) -> str | None:
        return str(value) if isinstance(value, (str, int)) and str(value).strip() else None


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
        text_field: str | None = None,
    ) -> tuple[BaseModel | None, str]:
        """`text_field`: when the answer is plain prose instead of JSON, use the prose as that field.
        Some models answer a "write the narration" request with the narration itself."""
        last = "empty"
        for _attempt in range(max(1, retries + 1)):
            raw = ""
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
                prose = (raw or "").strip()
                if text_field and prose and not prose.startswith(("{", "[", "```")):
                    try:
                        return schema.model_validate({text_field: prose}), "plain text"
                    except ValidationError:
                        pass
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
        if is_custom_model(model):
            return await self._custom_once(
                model=model.strip()[len(CUSTOM_PREFIX):],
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
            "model": RETIRED_MODELS.get(model.strip(), model.strip()),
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

    async def _custom_once(
        self,
        *,
        model: str,
        system: str,
        user: str,
        images: list[str] | None,
        temperature: float,
    ) -> str:
        """Own OpenAI-compatible endpoint with a bearer key. Text only. Never logs Authorization."""
        base = custom_base_url()
        if not base:
            raise ProviderError("CUSTOM_LLM_BASE_URL is not set (own endpoint, e.g. .../v1).", status_code=400, kind="provider")
        key = self.secrets.get("custom-llm")
        if not key:
            raise MissingApiKey("custom-llm")
        if any(images or []):
            raise ProviderError("The own endpoint model is text only; pick a vision model for images.", status_code=400, kind="provider")
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        from app import modal_budget

        server = modal_budget.server_for(base)
        try:
            entry = modal_budget.start(server, 60, app="atelier", ref="llm") if server else None
        except modal_budget.BudgetExceeded as exc:
            raise ProviderError(str(exc), status_code=402, kind="budget") from exc
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=httpx.Timeout(CUSTOM_TIMEOUT, connect=30.0)) as client:
                response = await client.post(f"{base}/chat/completions", headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                f"The own endpoint did not answer within {round(CUSTOM_TIMEOUT / 60)} minutes.", status_code=504, kind="provider"
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError("The own endpoint is not reachable.", status_code=502, kind="provider") from exc
        finally:
            modal_budget.finish(entry)
        if response.status_code >= 400:
            raise ProviderError(
                f"Own endpoint JSON call failed (HTTP {response.status_code}).",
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
        options: dict[str, Any] = {"temperature": temperature, "num_ctx": ollama_context(system, user)}
        if model in _OLLAMA_CPU_ONLY:
            options["num_gpu"] = 0
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": system}, message],
            "stream": False,
            "format": "json",
            "options": options,
            # Back-to-back calls reuse the loaded model; 20 s after the last one the graphics card is free again.
            "keep_alive": OLLAMA_KEEP_ALIVE,
        }
        response = await self._ollama_post(payload)
        detail = _ollama_error(response)
        if response.status_code >= 400 and "num_gpu" not in options and _OUT_OF_MEMORY.search(detail):
            # The model and its context do not fit the graphics card: run it from system RAM instead,
            # slower but working, and keep doing so for this model.
            _OLLAMA_CPU_ONLY.add(model)
            payload["options"] = {**options, "num_gpu": 0}
            response = await self._ollama_post(payload)
            detail = _ollama_error(response)
        if response.status_code >= 400:
            raise ProviderError(
                f"Ollama JSON call failed (HTTP {response.status_code}). {detail}".strip(),
                status_code=response.status_code,
                kind="provider",
            )
        data = response.json()
        return str((data.get("message") or {}).get("content") or "")

    async def _ollama_post(self, payload: dict[str, Any]) -> httpx.Response:
        # Local generation can take minutes per call; on the CPU alone, much longer.
        seconds = OLLAMA_TIMEOUT
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=seconds) as client:
                return await client.post(f"{ollama_base_url()}/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                f"The local model {payload.get('model')} did not answer within {round(seconds / 60)} minutes. "
                "It is too slow on this computer: pick a smaller local model or a cloud tier.",
                status_code=504,
                kind="provider",
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                "Ollama is not reachable. Start it (ollama serve) or set OLLAMA_HOST.",
                status_code=502,
                kind="provider",
            ) from exc


# A model Ollama keeps in system RAM (even one loaded by another process) answers slowly.
OLLAMA_TIMEOUT = 1800.0
_OUT_OF_MEMORY = re.compile(r"out[ -]of[ -]memory", re.I)
# Ollama models that did not fit the graphics card in this process; they run with num_gpu=0.
_OLLAMA_CPU_ONLY: set[str] = set()


def _ollama_error(response: httpx.Response) -> str:
    if response.status_code < 400:
        return ""
    try:
        return str(response.json().get("error") or "")
    except ValueError:
        return ""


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
