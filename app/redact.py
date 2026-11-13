from __future__ import annotations

import logging
import re
from typing import Any

_SECRET_PATTERNS = (
    re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|key)\s+)(\S+)"),
    re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)(\S+)"),
    re.compile(r"(?i)(x-api-key\s*[:=]\s*)(\S+)"),
    re.compile(r"\bsk-or-v1-[A-Za-z0-9]+"),
    re.compile(r"\bnvapi-[A-Za-z0-9_-]+"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}"),
)


def mask_key(value: str | None) -> str:
    if not value:
        return ""
    key = value.strip()
    if len(key) <= 8:
        return "••••"
    return f"{key[:4]}…{key[-4:]}"


def redact_text(text: str) -> str:
    if not text:
        return text
    out = text
    out = _SECRET_PATTERNS[0].sub(r"\1[redacted]", out)
    out = _SECRET_PATTERNS[1].sub(r"\1[redacted]", out)
    out = _SECRET_PATTERNS[2].sub(r"\1[redacted]", out)
    out = _SECRET_PATTERNS[3].sub("[redacted-openrouter-key]", out)
    out = _SECRET_PATTERNS[4].sub("[redacted-nvidia-key]", out)
    out = _SECRET_PATTERNS[5].sub("[redacted-key]", out)
    return out


def redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(token in lowered for token in ("key", "token", "secret", "authorization", "password")):
                redacted[key] = mask_key(str(item)) if item else item
            else:
                redacted[key] = redact_obj(item)
        return redacted
    if isinstance(value, list):
        return [redact_obj(item) for item in value]
    return value


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_text(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = redact_obj(record.args)
            else:
                record.args = tuple(redact_obj(arg) for arg in record.args)
        return True


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactingFilter())
