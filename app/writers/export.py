"""Hand a series script to Montage as a ready project."""

from __future__ import annotations

from app.errors import AtelierError, ValidationFailed
from app.montage import MontageService
from app.writers.models import SeriesSettings
from app.writers.store import SeriesStore


def _export(montage: MontageService, series: SeriesSettings, name: str, script: str, overwrite: bool) -> str:
    if montage.store.path_for(name).is_file():
        if not overwrite:
            raise AtelierError(
                f"Проектът „{name}“ вече съществува. Потвърди презаписване.", code="exists", status_code=409
            )
        montage.store.delete(name)
    montage.save_project({"name": name, "aspect": series.aspect, "style_id": series.style_id})
    montage.split_into_project(name, script)
    cast = [cid for cid in series.cast if montage.images.consistency.has_character(cid)]
    if cast:
        montage.set_cast(name, cast)
        montage.lock_hero(name, cast[0])
    if series.style_id:
        # The series look wins over the hero's own style.
        project = montage.store.load(name)
        project.style_id = series.style_id
        montage.store.save(project)
    return name


def export_pilot(montage: MontageService, store: SeriesStore, slug: str, *, overwrite: bool = False) -> str:
    series = store.load(slug)
    script = store.read_pilot(slug)
    if not script.strip():
        raise ValidationFailed("Първо генерирай пилота.")
    return _export(montage, series, f"{series.slug}-pilot", script, overwrite)


def export_episode(
    montage: MontageService, store: SeriesStore, slug: str, number: int, *, overwrite: bool = False
) -> str:
    series = store.load(slug)
    found = store.read_episode(slug, number)
    if found is None or not found[0].strip():
        raise ValidationFailed(f"Епизод {number} още не е написан.")
    return _export(montage, series, f"{series.slug}-e{int(number):02d}", found[0], overwrite)
