from __future__ import annotations

import json
from typing import Any

import httpx

from app.errors import ProviderError, classify_provider_http
from app.redact import redact_text


def extract_error_message(status: int, body: str) -> str:
    text = (body or "").strip()
    if not text:
        return f"HTTP {status}"
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return redact_text(text[:2000])
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("msg") or err.get("code")
            if msg:
                extra = []
                for key in ("supported", "supported_values", "param"):
                    if err.get(key) is not None:
                        extra.append(f"{key}={err[key]}")
                suffix = f" ({', '.join(extra)})" if extra else ""
                return redact_text(str(msg) + suffix)
            return redact_text(json.dumps(err)[:2000])
        if isinstance(err, str) and err.strip():
            return redact_text(err)
        for key in ("message", "detail", "reason"):
            if data.get(key):
                return redact_text(str(data[key]))
    return redact_text(text[:2000])


def raise_for_status(response: httpx.Response, *, fallback: str | None = None) -> None:
    if response.is_success:
        return
    message = extract_error_message(response.status_code, response.text)
    if fallback and not message:
        message = fallback
    raise classify_provider_http(response.status_code, message)


async def read_json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except json.JSONDecodeError as exc:
        raise ProviderError(
            message=f"Provider returned non-JSON (HTTP {response.status_code}).",
            status_code=response.status_code,
            kind="provider",
        ) from exc
    if isinstance(data, dict):
        return data
    return {"data": data}


def make_client(
    *,
    timeout: float = 60.0,
    headers: dict[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    base_url: str = "",
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=httpx.Timeout(timeout, connect=15.0),
        headers=headers,
        transport=transport,
        follow_redirects=True,
    )
