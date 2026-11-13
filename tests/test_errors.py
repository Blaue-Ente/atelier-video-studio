from app.errors import classify_provider_http
from app.redact import mask_key, redact_text


def test_classify_401_402_policy():
    assert classify_provider_http(401, "nope").kind == "auth"
    assert classify_provider_http(402, "Insufficient credits").kind == "credits"
    err = classify_provider_http(400, "Content policy violation: unsafe")
    assert err.kind == "content_policy"


def test_redact_keys():
    assert mask_key("sk-or-v1-abcdefghijklmnop") == "sk-o…mnop"
    text = redact_text("Authorization: Bearer sk-or-v1-abcdefghijklmnop")
    assert "abcdefghijklmnop" not in text
    assert "[redacted]" in text or "[redacted-openrouter-key]" in text
