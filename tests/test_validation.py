import pytest

from app.errors import ValidationFailed
from app.schemas import GenerateRequest, VideoModel
from app.validation import validate_request


def _model() -> VideoModel:
    return VideoModel(
        id="m",
        name="m",
        provider="openrouter",
        supported_durations=[4, 6, 8],
        supported_resolutions=["720p", "1080p"],
        supported_aspect_ratios=["16:9", "9:16"],
        supported_frame_images=["first_frame"],
    )


def _req(**kwargs) -> GenerateRequest:
    payload = {
        "provider": "openrouter",
        "model": "m",
        "prompt": "hello",
        "duration": 8,
        "resolution": "720p",
        "aspect_ratio": "16:9",
    }
    payload.update(kwargs)
    return GenerateRequest(**payload)


def test_accepts_supported_values():
    validate_request(_model(), _req())


def test_rejects_unsupported_duration():
    with pytest.raises(ValidationFailed) as exc:
        validate_request(_model(), _req(duration=5))
    assert "5" in str(exc.value)
    assert exc.value.supported["durations"] == [4, 6, 8]


def test_rejects_unsupported_aspect():
    with pytest.raises(ValidationFailed) as exc:
        validate_request(_model(), _req(aspect_ratio="21:9"))
    assert "21:9" in str(exc.value)


def test_rejects_last_frame_when_unsupported():
    with pytest.raises(ValidationFailed):
        validate_request(_model(), _req(last_frame="data:image/png;base64,aaa"))
