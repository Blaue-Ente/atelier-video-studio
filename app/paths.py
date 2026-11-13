from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Paths:
    root: Path
    data_dir: Path
    output_dir: Path
    db_path: Path
    secrets_path: Path
    settings_path: Path
    cache_dir: Path
    providers_dir: Path
    bundled_providers_dir: Path
    env_file: Path

    @classmethod
    def from_env(cls, root: Path | None = None) -> Paths:
        root = (root or repo_root()).resolve()
        data_dir = Path(os.environ.get("ATELIER_DATA_DIR", root / "data")).expanduser().resolve()
        output_dir = Path(
            os.environ.get("ATELIER_OUTPUT_DIR", data_dir / "output")
        ).expanduser().resolve()
        return cls(
            root=root,
            data_dir=data_dir,
            output_dir=output_dir,
            db_path=data_dir / "atelier.db",
            secrets_path=data_dir / "secrets.json",
            settings_path=data_dir / "settings.json",
            cache_dir=data_dir / "cache",
            providers_dir=data_dir / "providers",
            bundled_providers_dir=root / "config" / "providers",
            env_file=root / ".env",
        )

    @property
    def assets_dir(self) -> Path:
        return self.data_dir / "assets"

    @property
    def characters_dir(self) -> Path:
        return self.data_dir / "characters"

    @property
    def styles_dir(self) -> Path:
        return self.data_dir / "styles"

    @property
    def projects_dir(self) -> Path:
        return self.data_dir / "projects"

    @property
    def tts_cache_dir(self) -> Path:
        return self.cache_dir / "tts"

    @property
    def render_dir(self) -> Path:
        return self.data_dir / "render"

    @property
    def bundled_media_dir(self) -> Path:
        return self.root / "assets"

    @property
    def sfx_dir(self) -> Path:
        return self.data_dir / "sfx"

    @property
    def fonts_dir(self) -> Path:
        return self.bundled_media_dir / "fonts"

    def ensure(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.providers_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        self.characters_dir.mkdir(parents=True, exist_ok=True)
        self.styles_dir.mkdir(parents=True, exist_ok=True)
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.tts_cache_dir.mkdir(parents=True, exist_ok=True)
        self.render_dir.mkdir(parents=True, exist_ok=True)
        self.sfx_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "uploads").mkdir(parents=True, exist_ok=True)
        from app.sfx import ensure_sfx_library

        ensure_sfx_library(self)
