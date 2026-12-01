"""The OpenRouter model catalog: which text models exist now and what they cost.

The list is public (no API key, no user data is sent). It is cached in the data folder so
Settings can show it offline and warn when a chosen model has disappeared.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import httpx

from app.errors import ProviderError
from app.llm import is_custom_model, is_ollama_model
from app.paths import Paths

CATALOG_URL = "https://openrouter.ai/api/v1/models"


def _per_million(value: Any) -> float | None:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return None if price < 0 else round(price * 1_000_000, 4)


class ModelCatalog:
    def __init__(self, paths: Paths, *, transport: httpx.BaseTransport | None = None) -> None:
        self.paths = paths
        self._transport = transport

    @property
    def path(self):
        return self.paths.data_dir / "model-catalog.json"

    def load(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and isinstance(data.get("models"), list) else None

    async def refresh(self) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=30.0) as client:
                response = await client.get(CATALOG_URL)
        except httpx.HTTPError as exc:
            raise ProviderError("Каталогът на OpenRouter не се зареди (няма връзка).", status_code=502,
                                kind="provider") from exc
        if response.status_code >= 400:
            raise ProviderError(f"Каталогът на OpenRouter върна HTTP {response.status_code}.",
                                status_code=502, kind="provider")
        models = []
        for item in (response.json() or {}).get("data") or []:
            model_id = str(item.get("id") or "")
            if not model_id or model_id.endswith(":batch"):
                continue
            # Every writers-room call asks for a JSON object; models without response_format cannot answer.
            if "response_format" not in (item.get("supported_parameters") or []):
                continue
            pricing = item.get("pricing") or {}
            models.append(
                {
                    "id": model_id,
                    "name": str(item.get("name") or model_id),
                    "created": int(item.get("created") or 0),
                    "context": int(item.get("context_length") or 0),
                    "input_per_m": _per_million(pricing.get("prompt")),
                    "output_per_m": _per_million(pricing.get("completion")),
                }
            )
        models.sort(key=lambda m: m["created"], reverse=True)
        data = {
            "fetched_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "models": models,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.path)
        return data

    def check(self, model_ids: list[str]) -> dict[str, dict[str, Any]]:
        """ok / missing (gone from OpenRouter) / local (Ollama) / unknown (catalog never loaded)."""
        data = self.load()
        known = {m["id"]: m for m in data["models"]} if data else {}
        result: dict[str, dict[str, Any]] = {}
        for model_id in model_ids:
            clean = (model_id or "").strip()
            if is_ollama_model(clean):
                result[model_id] = {"state": "local"}
            elif is_custom_model(clean):
                result[model_id] = {"state": "custom"}
            elif data is None:
                result[model_id] = {"state": "unknown"}
            elif clean in known:
                found = known[clean]
                result[model_id] = {
                    "state": "ok",
                    "name": found["name"],
                    "input_per_m": found["input_per_m"],
                    "output_per_m": found["output_per_m"],
                }
            else:
                result[model_id] = {"state": "missing"}
        return result
