"""Writer tiers (basic / good / frontier / local), the OpenRouter model catalog and retired model ids."""

from __future__ import annotations

import json

import httpx
import pytest

from tests.test_writers import FakeWriterLLM, _new_series

CATALOG = {
    "data": [
        {"id": "openai/gpt-6-luna", "name": "OpenAI: GPT-6 Luna", "created": 1790000000,
         "context_length": 1050000, "pricing": {"prompt": "0.0000001", "completion": "0.0000005"},
         "supported_parameters": ["response_format", "temperature"]},
        {"id": "anthropic/claude-sonnet-5.5", "name": "Anthropic: Claude Sonnet 5.5", "created": 1791000000,
         "context_length": 1000000, "pricing": {"prompt": "0.000002", "completion": "0.00001"},
         "supported_parameters": ["response_format"]},
        {"id": "some/image-only", "name": "No JSON", "created": 1792000000, "context_length": 1000,
         "pricing": {"prompt": "0", "completion": "0"}, "supported_parameters": ["temperature"]},
    ]
}


def _catalog_transport(seen: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert "authorization" not in {k.lower() for k in request.headers}  # the catalog needs no key
        return httpx.Response(200, json=CATALOG)

    return httpx.MockTransport(handler)


@pytest.fixture
def mrt(montage_runtime):
    fake = FakeWriterLLM()
    montage_runtime.montage.llm.chat_fn = fake
    montage_runtime.writers.fake = fake
    return montage_runtime


# ---------- settings and model resolution ----------


def test_default_tiers_point_at_current_models(mrt):
    s = mrt.settings.current
    assert set(s.writer_tiers) == {"basic", "good", "frontier", "local"}
    assert s.writer_tiers["local"].startswith("ollama:")
    assert all("grok-4-fast" not in m for m in s.writer_tiers.values())
    assert s.writer_default_tier == "good"


def test_new_series_uses_the_default_tier_and_the_tier_model(mrt):
    from app.writers.api import create_series

    series = create_series(mrt, {"title": "Tiered", "format_id": "micro-series"})
    assert series.writer_tier == "good"
    models = mrt.writers.models_for(series)
    assert models["write"] == mrt.settings.current.writer_tiers["good"]


def test_custom_model_keeps_the_series_model(mrt):
    from app.writers.api import create_series

    series = create_series(mrt, {"title": "Own", "format_id": "micro-series", "writer_model": "ollama:qwen2.5:7b"})
    assert series.writer_tier == "custom"
    assert mrt.writers.models_for(series)["write"] == "ollama:qwen2.5:7b"


async def test_planning_runs_one_tier_up(mrt):
    """Bible and outline are few tokens but carry the story: the basic tier plans with the good model."""
    mrt.settings.update({"writer_tiers": {"basic": "cheap/model", "good": "better/model",
                                          "frontier": "best/model", "local": "ollama:x"}})
    used: list[tuple[str, str]] = []
    fake = mrt.writers.fake

    async def chat(*, system, user, model, images=None):
        used.append((system.splitlines()[0], model))
        return await fake(system=system, user=user, model=model, images=images)

    mrt.montage.llm.chat_fn = chat
    slug = _new_series(mrt.writers, episode_count=1)
    mrt.series.save(mrt.series.load(slug).model_copy(update={"writer_tier": "basic"}))
    await mrt.writers.run(slug, "all")
    by_stage = {stage: model for stage, model in used}
    assert by_stage["[stage:bible]"] == "better/model"
    assert by_stage["[stage:outline]"] == "better/model"
    assert by_stage["[stage:scene]"] == "cheap/model"
    assert by_stage["[stage:pilot]"] == "cheap/model"

    mrt.settings.update({"writer_plan_boost": False})
    used.clear()
    await mrt.writers.run(slug, "bible")
    assert used[0][1] == "cheap/model"


def test_frontier_and_local_do_not_boost(mrt):
    from app.writers.api import create_series

    s = create_series(mrt, {"title": "Top", "format_id": "micro-series", "writer_tier": "frontier"})
    models = mrt.writers.models_for(s)
    assert models["plan"] == models["write"] == mrt.settings.current.writer_tiers["frontier"]
    local = create_series(mrt, {"title": "Home", "format_id": "micro-series", "writer_tier": "local"})
    assert mrt.writers.models_for(local)["plan"] == mrt.settings.current.writer_tiers["local"]


def test_unknown_tier_is_rejected(mrt, montage_client):
    res = montage_client.post("/api/series", json={"title": "X", "format_id": "micro-series", "writer_tier": "ultra"})
    assert res.status_code == 400


def test_settings_api_accepts_tiers(mrt, montage_client):
    tiers = {"basic": "a/b", "good": "c/d", "frontier": "e/f", "local": "ollama:g"}
    res = montage_client.put("/api/settings", json={"writer_tiers": tiers, "writer_default_tier": "frontier",
                                                     "writer_plan_boost": False})
    assert res.status_code == 200
    s = res.json()["settings"]
    assert s["writer_tiers"] == tiers and s["writer_default_tier"] == "frontier" and s["writer_plan_boost"] is False
    bad = montage_client.put("/api/settings", json={"writer_default_tier": "ultra"})
    assert bad.status_code == 400


def test_cli_new_and_set_take_a_tier(mrt, monkeypatch, capsys):
    import app.cli as cli

    monkeypatch.setattr(cli, "build_runtime", lambda *a, **k: mrt)
    assert cli.main(["series", "new", "--title", "Cli Tier", "--format", "micro-series", "--tier", "basic",
                     "--json"]) == 0
    slug = json.loads(capsys.readouterr().out)["slug"]
    assert mrt.series.load(slug).writer_tier == "basic"
    assert cli.main(["series", "set", slug, "--tier", "frontier"]) == 0
    assert mrt.series.load(slug).writer_tier == "frontier"
    assert cli.main(["series", "set", slug, "--model", "ollama:mine"]) == 0
    loaded = mrt.series.load(slug)
    assert loaded.writer_tier == "custom" and loaded.writer_model == "ollama:mine"


# ---------- the catalog ----------


async def test_catalog_refresh_caches_json_models_and_flags_missing(runtime):
    from app.model_catalog import ModelCatalog

    seen: list[str] = []
    catalog = ModelCatalog(runtime.paths, transport=_catalog_transport(seen))
    assert catalog.load() is None
    data = await catalog.refresh()
    assert seen == ["https://openrouter.ai/api/v1/models"]
    ids = [m["id"] for m in data["models"]]
    assert ids == ["anthropic/claude-sonnet-5.5", "openai/gpt-6-luna"]  # newest first, JSON-capable only
    luna = next(m for m in data["models"] if m["id"] == "openai/gpt-6-luna")
    assert luna["input_per_m"] == pytest.approx(0.1) and luna["output_per_m"] == pytest.approx(0.5)
    assert ModelCatalog(runtime.paths).load()["fetched_at"] == data["fetched_at"]  # cached on disk

    status = catalog.check(["openai/gpt-6-luna", "x-ai/grok-4-fast", "ollama:gemma4:12b"])
    assert status["openai/gpt-6-luna"]["state"] == "ok"
    assert status["x-ai/grok-4-fast"]["state"] == "missing"
    assert status["ollama:gemma4:12b"]["state"] == "local"


def test_catalog_unknown_before_first_refresh(runtime):
    from app.model_catalog import ModelCatalog

    assert ModelCatalog(runtime.paths).check(["openai/gpt-6-luna"])["openai/gpt-6-luna"]["state"] == "unknown"


def test_tiers_endpoint_reports_status(mrt, montage_client):
    res = montage_client.get("/api/writer-tiers")
    assert res.status_code == 200
    body = res.json()
    assert set(body["tiers"]) == {"basic", "good", "frontier", "local"}
    assert body["status"]["local"]["state"] == "local"
    assert body["catalog"]["fetched_at"] is None


# ---------- retired OpenRouter ids ----------


async def test_retired_default_models_are_replaced(monkeypatch):
    from app.llm import DEFAULT_STORYBOARD_MODEL, DEFAULT_VISION_MODEL, RETIRED_MODELS, JsonLLM
    from app.writers.models import SceneText

    assert "grok" not in DEFAULT_STORYBOARD_MODEL and "grok-2" not in DEFAULT_VISION_MODEL
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"text": "ok"}'}}]})

    class _Key:
        def get(self, _provider):
            return "sk-test"

    llm = JsonLLM(_Key(), transport=httpx.MockTransport(handler))
    await llm.complete(model="x-ai/grok-4-fast", system="s", user="u", schema=SceneText, retries=0)
    assert seen[0]["model"] == RETIRED_MODELS["x-ai/grok-4-fast"]
