from __future__ import annotations

import json
import os
from pathlib import Path

from app.paths import Paths
from app.redact import mask_key

ENV_KEY_ALIASES: dict[str, str | tuple[str, ...]] = {
    "openrouter": "OPENROUTER_API_KEY",
    "novita": "NOVITA_API_KEY",
    "novita-image": "NOVITA_API_KEY",
    "nvidia": "NVIDIA_API_KEY",
    "nvidia-nim": "NVIDIA_API_KEY",
    "fal": ("FAL_KEY", "FAL_API_KEY"),
    "replicate": "REPLICATE_API_TOKEN",
    "elevenlabs": "ELEVENLABS_API_KEY",
    "modal-ltx": "MODAL_VIDEO_API_KEY",
    "modal-lipsync": "MODAL_LIPSYNC_API_KEY",
}


def env_names_for(provider_id: str) -> list[str]:
    pid = provider_id.strip().lower()
    alias = ENV_KEY_ALIASES.get(pid)
    if alias is None:
        return [f"{pid.upper().replace('-', '_')}_API_KEY"]
    if isinstance(alias, str):
        return [alias]
    return [str(name) for name in alias]


class SecretStore:
    """API keys live in .env and/or data/secrets.json. secrets.json wins."""

    def __init__(self, paths: Paths) -> None:
        self.paths = paths
        self._file_keys: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        self._file_keys = {}
        path = self.paths.secrets_path
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(raw, dict):
            self._file_keys = {
                str(k).strip().lower(): str(v).strip()
                for k, v in raw.items()
                if isinstance(v, str) and v.strip()
            }

    def get(self, provider_id: str) -> str | None:
        pid = provider_id.strip().lower()
        if pid in self._file_keys:
            return self._file_keys[pid]
        for env_name in env_names_for(pid):
            value = os.environ.get(env_name, "").strip()
            if value:
                return value
        return None

    def set(self, provider_id: str, api_key: str | None) -> None:
        pid = provider_id.strip().lower()
        self.reload()
        if api_key and api_key.strip():
            self._file_keys[pid] = api_key.strip()
        else:
            self._file_keys.pop(pid, None)
        self._write()

    def present(self) -> dict[str, bool]:
        ids = set(self._file_keys)
        for pid in ENV_KEY_ALIASES:
            if any(os.environ.get(name) for name in env_names_for(pid)):
                ids.add(pid)
        return {pid: bool(self.get(pid)) for pid in sorted(ids)}

    def masked(self) -> dict[str, str]:
        return {pid: mask_key(self.get(pid)) for pid, present in self.present().items() if present}

    def _write(self) -> None:
        path: Path = self.paths.secrets_path
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._file_keys, indent=2, sort_keys=True) + "\n"
        path.write_text(payload, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
