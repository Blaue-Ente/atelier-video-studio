"""A storyboard with a loosely typed side field must not be thrown away whole.

Real case: openai/gpt-6-luna returned every beat's sfx as a sentence instead of a list, the whole
storyboard failed validation, and Montage fell back to raw narration lines as image prompts.
"""

from __future__ import annotations

from app.llm import StoryboardLLM


def test_loose_side_fields_are_coerced_not_fatal():
    parsed = StoryboardLLM.model_validate({"beats": [
        {"id": "b1", "prompt": "rainy bus shelter at night", "sfx": "Tires hiss on wet road.",
         "subject": "ria", "overlay": "a phone message", "is_hook": "true"},
        {"id": "b2", "prompt": "steam over a pot", "sfx": [{"id": "steam"}, "bubble"], "subject": None},
    ]})
    b1, b2 = parsed.beats
    assert b1.prompt == "rainy bus shelter at night"
    assert b1.sfx == [] and b1.subject == ["ria"] and b1.overlay is None and b1.is_hook is True
    assert b2.sfx == [{"id": "steam"}] and b2.subject == []
