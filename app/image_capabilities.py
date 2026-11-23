from __future__ import annotations

from typing import Literal

from app.schemas import ImageModel

ReferenceSupport = Literal["yes", "limited", "no"]


def reference_support(model: ImageModel) -> ReferenceSupport:
    if model.input_images is True:
        return "yes"
    if model.input_images is False:
        return "no"
    return "limited"


def reference_note(model: ImageModel, character_has_refs: bool) -> str | None:
    support = reference_support(model)
    if support == "yes":
        if character_has_refs:
            return None
        return "Героят няма референтни снимки — постоянството разчита само на описанието."
    if not character_has_refs:
        return None
    return (
        "Този модел не използва референтните снимки на героя — постоянството разчита само на "
        "описанието и seed-а. За най-добро съвпадение на лицето използвай облачен модел."
    )
