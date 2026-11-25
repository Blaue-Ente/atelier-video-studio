import pytest

from app.cost import estimate_cost, estimate_image_cost
from app.schemas import GenerateRequest, ImageGenerateRequest, ImageModel, VideoModel


def _model(skus: dict) -> VideoModel:
    return VideoModel(id="x", name="x", provider="openrouter", pricing_skus=skus)


def _req(**kwargs) -> GenerateRequest:
    payload = {"provider": "openrouter", "model": "x", "prompt": "a cat", "duration": 5, "resolution": "720p"}
    payload.update(kwargs)
    return GenerateRequest(**payload)


def test_per_video_second_times_duration():
    est = estimate_cost(_model({"per-video-second": "0.50"}), _req())
    assert est.known is True
    assert est.amount_usd == 2.5


def test_resolution_specific_sku_preferred():
    est = estimate_cost(
        _model({"per-video-second": "0.50", "per-video-second-720p": "0.10", "per-video-second-1080p": "0.75"}),
        _req(resolution="720p"),
    )
    assert est.known is True
    assert est.amount_usd == 0.5
    assert est.sku_used == "per-video-second-720p"


def test_duration_seconds_480p():
    est = estimate_cost(_model({"duration_seconds_480p": "0.08"}), _req(resolution="480p", duration=8))
    assert est.known is True
    assert abs(est.amount_usd - 0.64) < 1e-9


def test_cents_per_video_output_second():
    est = estimate_cost(
        _model({"cents_per_video_output_second_720p": "12"}),
        _req(resolution="720p", duration=5),
    )
    assert est.known is True
    assert abs(est.amount_usd - 0.60) < 1e-9


def test_video_tokens_unknown():
    est = estimate_cost(_model({"video_tokens": "0.0000024"}), _req())
    assert est.known is False
    assert est.amount_usd is None
    assert "token" in (est.reason or "").lower()


def test_flat_generate_sku():
    est = estimate_cost(_model({"generate": "0.50"}), _req())
    assert est.known is True
    assert est.amount_usd == 0.5


def test_missing_duration_for_per_second_is_unknown():
    est = estimate_cost(_model({"per-video-second": "0.50"}), _req(duration=None))
    assert est.known is False


def test_empty_skus_unknown():
    est = estimate_cost(_model({}), _req())
    assert est.known is False


def _or_image(pricing: dict, model_id: str = "img") -> ImageModel:
    return ImageModel(id=model_id, name=model_id, provider="openrouter", extra={"pricing": pricing})


def test_token_priced_image_models_are_not_free():
    """OpenRouter prices most image models per output token, with pricing.image = 0 (input images)."""
    req = ImageGenerateRequest(provider="openrouter", model="img", prompt="x", n=2)
    est = estimate_image_cost(_or_image({"prompt": "0", "image": "0", "image_output": "0.00000167664670658683"}), req)
    assert est.known is True
    assert est.amount_usd > 0


def test_token_priced_estimates_match_measured_bills():
    """Nov 2026, 16:9 and 9:16 stills: Seedream 5.0 Flash billed $0.477 for 29, Flux-3 Klein $0.126 for 16.
    The old 1670-token guess estimated $0.21 and $0.05, so a spend cap would have let ~2.3x through."""
    seedream = _or_image({"image_output": "0.0000043113772455"}, "bytedance-seed/seedream-5-0-flash")
    flux = _or_image({"image_output": "0.0000019161676646"}, "black-forest-labs/flux-3-image-klein")
    for model, n, billed in ((seedream, 29, 0.477), (flux, 16, 0.126)):
        req = ImageGenerateRequest(provider="openrouter", model=model.id, prompt="x", n=n)
        assert estimate_image_cost(model, req).amount_usd == pytest.approx(billed, rel=0.1)
    # Gemini images stay at their documented ~1290 tokens (1670 keeps a margin).
    req = ImageGenerateRequest(provider="openrouter", model="g", prompt="x", n=2)
    gemini = estimate_image_cost(_or_image({"prompt": "0.0000015", "image_output": "0.00003"},
                                           "google/gemini-3-flash-image"), req)
    assert gemini.amount_usd == pytest.approx(2 * 0.0501, rel=0.01)


def test_free_variant_is_known_free():
    model = ImageModel(id="recraft/recraft-v4.1-flash-v2:free", name="free", provider="openrouter",
                       extra={"pricing": {"prompt": "0", "completion": "0"}})
    est = estimate_image_cost(model, ImageGenerateRequest(provider="openrouter", model=model.id, prompt="x", n=3))
    assert est.known is True and est.amount_usd == 0


def test_zero_image_price_alone_is_not_an_estimate():
    req = ImageGenerateRequest(provider="openrouter", model="img", prompt="x", n=1)
    est = estimate_image_cost(_or_image({"prompt": "0", "image": "0"}), req)
    assert not (est.known and est.amount_usd == 0)


def test_image_pricing_times_n():
    model = ImageModel(
        id="img",
        name="img",
        provider="openrouter",
        extra={"pricing": {"image": "0.03"}},
    )
    req = ImageGenerateRequest(provider="openrouter", model="img", prompt="x", n=2)
    est = estimate_image_cost(model, req)
    assert est.known is True
    assert est.amount_usd == 0.06
