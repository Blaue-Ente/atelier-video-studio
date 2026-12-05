from __future__ import annotations

import re
import uuid
from pathlib import Path

import yaml

from app.character_views import DEFAULT_OUTFIT, DEFAULT_VIEW, VIEWS
from app.db import utcnow
from app.errors import AtelierError, ValidationFailed
from app.images import decode_data_url, mime_to_suffix, sniff_image_mime
from app.paths import Paths
from app.schemas import ConsistencyEntity

_SLUG = re.compile(r"[^a-zA-Z0-9]+")


def _safe_id(entity_id: str) -> bool:
    return bool(entity_id) and entity_id not in (".", "..") and not re.search(r"[\\/]", entity_id)


class ConsistencyStore:
    """Reusable characters and styles for prompt/look consistency (Постоянство)."""

    def __init__(self, paths: Paths) -> None:
        self.paths = paths

    def list_characters(self) -> list[ConsistencyEntity]:
        return self._list(self.paths.characters_dir, "character")

    def list_styles(self) -> list[ConsistencyEntity]:
        return self._list(self.paths.styles_dir, "style")

    def get_character(self, entity_id: str) -> ConsistencyEntity:
        return self._get(self.paths.characters_dir, entity_id, "character")

    def list_singers(self) -> list[ConsistencyEntity]:
        """Characters marked as singers (profile.singer), for the music video's constant performer."""
        return [c for c in self.list_characters() if c.profile.get("singer") is True]

    def get_singer(self, entity_id: str) -> ConsistencyEntity:
        if not self.has_character(entity_id):
            raise ValidationFailed("Няма такъв певец.")
        entity = self.get_character(entity_id)
        if entity.profile.get("singer") is not True:
            raise ValidationFailed("Няма такъв певец.")
        return entity

    def has_character(self, entity_id: str) -> bool:
        return (self.paths.characters_dir / entity_id / "meta.yaml").is_file()

    def unique_character_id(self, name: str) -> str:
        """A slug that does not collide with an existing character (saving a taken id would overwrite it)."""
        base = slugify(name)
        candidate, number = base, 2
        while self.has_character(candidate):
            candidate = f"{base}-{number}"
            number += 1
        return candidate

    def get_style(self, entity_id: str) -> ConsistencyEntity:
        return self._get(self.paths.styles_dir, entity_id, "style")

    def has_style(self, entity_id: str) -> bool:
        return (self.paths.styles_dir / entity_id / "meta.yaml").is_file()

    def ensure_presets(self) -> None:
        """Seed the built-in looks once. A preset the user deleted stays deleted."""
        source = self.paths.root / "config" / "styles" / "presets.yaml"
        if not source.is_file():
            return
        marker = self.paths.styles_dir / ".presets-seeded.yaml"
        seeded: list[str] = []
        if marker.is_file():
            seeded = list(yaml.safe_load(marker.read_text(encoding="utf-8")) or [])
        presets = yaml.safe_load(source.read_text(encoding="utf-8")) or []
        changed = False
        for preset in presets:
            preset_id = str(preset.get("id") or "")
            if not preset_id or preset_id in seeded:
                continue
            if not self.has_style(preset_id):
                self.save_style(
                    {
                        "id": preset_id,
                        "name": preset.get("name") or preset_id,
                        "description": preset.get("description") or "",
                        "profile": {"preset": True},
                    }
                )
            seeded.append(preset_id)
            changed = True
        if changed:
            self.paths.styles_dir.mkdir(parents=True, exist_ok=True)
            marker.write_text(yaml.safe_dump(seeded, allow_unicode=True), encoding="utf-8")

    def resolve_character(self, character_id: str, project: str | None = None) -> ConsistencyEntity:
        """The project's frozen copy of the character (its cast member, else its confirmed hero) when
        there is one, otherwise the catalog entry. The copy keeps a series looking the same even if
        the catalog entry is edited or deleted."""
        if project:
            from app.projects import slugify

            folder = self.paths.projects_dir / slugify(project)
            member = self.read_folder(folder / "cast" / character_id) if _safe_id(character_id) else None
            if member:
                return member
            locked = self.read_folder(folder / "hero")
            if locked and locked.id == character_id:
                return locked
        return self.get_character(character_id)

    def resolve_style_for(self, character: ConsistencyEntity | None, style_id: str | None) -> ConsistencyEntity | None:
        """An explicit style wins; otherwise the hero's own fixed style (skipped if it was deleted)."""
        if style_id:
            return self.get_style(str(style_id))
        hero_style = character.profile.get("style_id") if character else None
        if hero_style and self.has_style(str(hero_style)):
            return self.get_style(str(hero_style))
        return None

    def read_folder(self, folder: Path, kind: str = "character") -> ConsistencyEntity | None:
        """A character stored outside the catalog (a project's locked hero), or None."""
        if not (folder / "meta.yaml").is_file():
            return None
        return self._read(folder, kind)

    def save_character(self, payload: dict) -> ConsistencyEntity:
        return self._save(self.paths.characters_dir, payload, "character")

    def save_style(self, payload: dict) -> ConsistencyEntity:
        return self._save(self.paths.styles_dir, payload, "style")

    def delete_character(self, entity_id: str) -> None:
        self._delete(self.paths.characters_dir, entity_id, "character")

    def delete_style(self, entity_id: str) -> None:
        self._delete(self.paths.styles_dir, entity_id, "style")

    def add_image(
        self,
        kind: str,
        entity_id: str,
        data_url: str,
        *,
        view: str | None = None,
        outfit: str | None = None,
    ) -> ConsistencyEntity:
        if view is not None and view not in VIEWS:
            raise ValidationFailed("Непознат изглед.")
        root = self.paths.characters_dir if kind == "character" else self.paths.styles_dir
        entity = self._get(root, entity_id, kind)
        data, mime = decode_data_url(data_url)
        mime = mime or sniff_image_mime(data)
        folder = root / entity.id / "refs"
        folder.mkdir(parents=True, exist_ok=True)
        index = len(entity.image_paths)
        taken = [int(f.stem) for f in folder.iterdir() if f.stem.isdigit()]
        number = max(taken, default=-1) + 1
        dest = folder / f"{number}{mime_to_suffix(mime)}"
        dest.write_bytes(data)
        entity.image_paths.append(str(dest))
        if view is not None or outfit is not None:
            _set_view(entity, index, view or DEFAULT_VIEW, outfit or DEFAULT_OUTFIT)
        entity.updated_at = utcnow()
        self._write_meta(root / entity.id, entity)
        return entity

    def tag_image(self, kind: str, entity_id: str, index: int, *, view: str, outfit: str) -> ConsistencyEntity:
        if view not in VIEWS:
            raise ValidationFailed("Непознат изглед.")
        root = self.paths.characters_dir if kind == "character" else self.paths.styles_dir
        entity = self._get(root, entity_id, kind)
        if not 0 <= index < len(entity.image_paths):
            raise ValidationFailed("Няма такава снимка.")
        _set_view(entity, index, view, outfit or DEFAULT_OUTFIT)
        entity.updated_at = utcnow()
        self._write_meta(root / entity.id, entity)
        return entity

    def remove_image(self, kind: str, entity_id: str, index: int) -> ConsistencyEntity:
        root = self.paths.characters_dir if kind == "character" else self.paths.styles_dir
        entity = self._get(root, entity_id, kind)
        if not 0 <= index < len(entity.image_paths):
            raise ValidationFailed("Няма такава снимка.")
        Path(entity.image_paths.pop(index)).unlink(missing_ok=True)
        views = entity.profile.get("views")
        if isinstance(views, list):
            entity.profile["views"] = [
                {**item, "index": int(item["index"]) - 1 if int(item["index"]) > index else int(item["index"])}
                for item in views
                if isinstance(item, dict) and _int_or_none(item.get("index")) not in (None, index)
            ]
        entity.updated_at = utcnow()
        self._write_meta(root / entity.id, entity)
        return entity

    def _list(self, root: Path, kind: str) -> list[ConsistencyEntity]:
        if not root.is_dir():
            return []
        items = []
        for folder in sorted(root.iterdir()):
            if folder.is_dir() and (folder / "meta.yaml").is_file():
                try:
                    items.append(self._read(folder, kind))
                except (OSError, yaml.YAMLError, ValidationFailed):
                    continue
        return items

    def _get(self, root: Path, entity_id: str, kind: str) -> ConsistencyEntity:
        folder = root / entity_id
        if not (folder / "meta.yaml").is_file():
            raise AtelierError(f"{kind.title()} not found.", code="not_found", status_code=404)
        return self._read(folder, kind)

    def _save(self, root: Path, payload: dict, kind: str) -> ConsistencyEntity:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValidationFailed("A name is required.")
        if payload.get("profile") is not None and not isinstance(payload["profile"], dict):
            raise ValidationFailed("Профилът трябва да е обект.")
        entity_id = str(payload.get("id") or slugify(name))
        folder = root / entity_id
        existing = None
        if (folder / "meta.yaml").is_file():
            existing = self._read(folder, kind)
        now = utcnow()
        entity = ConsistencyEntity(
            id=entity_id,
            name=name,
            description=str(payload.get("description") or ""),
            seed=_as_int(payload.get("seed")),
            image_paths=list(existing.image_paths) if existing else [],
            created_at=(existing.created_at if existing else now),
            updated_at=now,
            kind=kind,
            profile=_merged_profile(payload.get("profile"), existing),
        )
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "refs").mkdir(parents=True, exist_ok=True)
        self._write_meta(folder, entity)
        for image in payload.get("images") or []:
            if isinstance(image, str) and image.startswith("data:"):
                self.add_image(kind, entity.id, image)
        return self._get(root, entity.id, kind)

    def _delete(self, root: Path, entity_id: str, kind: str) -> None:
        folder = root / entity_id
        if not folder.exists():
            raise AtelierError(f"{kind.title()} not found.", code="not_found", status_code=404)
        import shutil

        shutil.rmtree(folder)

    def _read(self, folder: Path, kind: str) -> ConsistencyEntity:
        raw = yaml.safe_load((folder / "meta.yaml").read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ValidationFailed(f"Broken {kind} metadata in {folder}")
        images = []
        for item in raw.get("images") or []:
            path = Path(item)
            if not path.is_absolute():
                path = folder / path
            if path.is_file():
                images.append(str(path))
        return ConsistencyEntity(
            id=str(raw.get("id") or folder.name),
            name=str(raw.get("name") or folder.name),
            description=str(raw.get("description") or ""),
            seed=_as_int(raw.get("seed")),
            image_paths=images,
            created_at=str(raw.get("created_at") or ""),
            updated_at=str(raw.get("updated_at") or ""),
            kind=kind,
            profile=dict(raw.get("profile") or {}),
        )

    def _write_meta(self, folder: Path, entity: ConsistencyEntity) -> None:
        rel_images = []
        for path in entity.image_paths:
            try:
                rel_images.append(str(Path(path).resolve().relative_to(folder.resolve())))
            except ValueError:
                rel_images.append(path)
        payload = {
            "id": entity.id,
            "name": entity.name,
            "description": entity.description,
            "seed": entity.seed,
            "images": rel_images,
            "created_at": entity.created_at,
            "updated_at": entity.updated_at,
            "kind": entity.kind,
            "profile": dict(entity.profile),
        }
        (folder / "meta.yaml").write_text(
            yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )


# Bulgarian streamlined transliteration, so "Филя" becomes "filya" instead of a random id.
_TRANSLIT = str.maketrans(
    {
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i",
        "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s",
        "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sht",
        "ъ": "a", "ь": "y", "ю": "yu", "я": "ya", "ё": "yo", "э": "e", "ы": "y", "і": "i", "ї": "yi", "є": "ye",
    }
)


def slugify(name: str) -> str:
    slug = _SLUG.sub("-", name.strip().lower().translate(_TRANSLIT)).strip("-")
    return slug or uuid.uuid4().hex[:8]


_KEPT_PROFILE_KEYS = ("identity", "outfits", "views")


def _merged_profile(new: dict | None, existing: ConsistencyEntity | None) -> dict:
    """The payload's profile; identity/outfits/views it omits are kept from the saved one."""
    if not new:
        return dict(existing.profile) if existing else {}
    profile = dict(new)
    if existing:
        for key in _KEPT_PROFILE_KEYS:
            if key not in profile and key in existing.profile:
                profile[key] = existing.profile[key]
    return profile


def _int_or_none(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _set_view(entity: ConsistencyEntity, index: int, view: str, outfit: str) -> None:
    views = [
        item
        for item in (entity.profile.get("views") or [])
        if isinstance(item, dict) and _int_or_none(item.get("index")) != index
    ]
    views.append({"index": index, "view": view, "outfit": outfit})
    views.sort(key=lambda item: int(item["index"]))
    entity.profile["views"] = views


def _as_int(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
