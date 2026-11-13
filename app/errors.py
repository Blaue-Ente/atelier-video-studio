from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class AtelierError(Exception):
    def __init__(self, message: str, *, code: str = "error", status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code

    def to_dict(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, "status": self.status_code}}


class ValidationFailed(AtelierError):
    def __init__(self, message: str, *, supported: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="validation_error", status_code=400)
        self.supported = supported or {}

    def to_dict(self) -> dict[str, Any]:
        body = super().to_dict()
        if self.supported:
            body["error"]["supported"] = self.supported
        return body


class SpendCapExceeded(AtelierError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="spend_cap", status_code=402)


class MissingApiKey(AtelierError):
    def __init__(self, provider_id: str) -> None:
        super().__init__(
            f"No API key configured for provider '{provider_id}'. Add it in Settings or .env.",
            code="missing_api_key",
            status_code=401,
        )


@dataclass
class ProviderError(AtelierError):
    message: str
    status_code: int = 502
    code: str = "provider_error"
    kind: str = "provider"
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        Exception.__init__(self, self.message)

    def to_dict(self) -> dict[str, Any]:
        body = {
            "error": {
                "code": self.code,
                "message": self.message,
                "status": self.status_code,
                "kind": self.kind,
            }
        }
        if self.details:
            body["error"]["details"] = self.details
        return body


def classify_provider_http(status: int, message: str) -> ProviderError:
    text = (message or "").strip() or f"Provider returned HTTP {status}"
    lowered = text.lower()
    kind = "provider"
    code = "provider_error"
    if any(token in lowered for token in ("content policy", "safety", "moderation", "nsfw")):
        kind = "content_policy"
        code = "content_policy"
    elif status == 400:
        kind = "validation"
        code = "validation_error"
    elif status in (401, 403):
        kind = "auth"
        code = "unauthorized"
    elif status == 402:
        kind = "credits"
        code = "insufficient_credits"
        text = _prefer(
            text,
            "Insufficient credits on this provider (HTTP 402). Top up the account and retry.",
        )
    elif status == 429:
        kind = "rate_limit"
        code = "rate_limited"
    return ProviderError(message=text, status_code=status if status >= 400 else 502, code=code, kind=kind)


def _prefer(message: str, fallback: str) -> str:
    if message and "402" not in message and "payment" not in message.lower() and "credit" not in message.lower():
        return f"{fallback} Provider said: {message}"
    return message or fallback
