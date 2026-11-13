from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@dataclass
class WordTimestamp:
    word: str
    start: float
    end: float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TTSResult:
    path: Path
    duration: float
    timestamps: list[WordTimestamp] = field(default_factory=list)
    cached: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class TTSEngine(Protocol):
    id: str
    display_name: str
    docs_url: str
    unverified: bool

    def installed(self) -> bool: ...

    def has_key(self) -> bool: ...

    def voices(self) -> list[dict[str, str]]: ...

    def install_hint(self) -> dict[str, str]: ...

    def public_info(self) -> dict: ...

    def synthesize(self, text: str, *, voice: str | None, dest: Path) -> TTSResult: ...
