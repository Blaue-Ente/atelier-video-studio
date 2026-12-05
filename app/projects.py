from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.beats import Beat
from app.errors import AtelierError, ValidationFailed
from app.paths import Paths
from app.scriptsplit import ScriptScene, split_script

_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,80}$")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass
class SceneState:
    id: str
    title: str
    text: str
    shot_prompt: str = ""
    asset_ids: list[str] = field(default_factory=list)
    duration: float | None = None
    narration_path: str | None = None
    timestamps: list[dict] = field(default_factory=list)
    beats: list[Beat] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["beats"] = [beat.to_dict() if hasattr(beat, "to_dict") else beat for beat in self.beats]
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SceneState:
        beats = []
        for item in data.get("beats") or []:
            if isinstance(item, Beat):
                beats.append(item)
            elif isinstance(item, dict):
                beats.append(Beat.from_dict(item))
        return cls(
            id=str(data.get("id") or "s01"),
            title=str(data.get("title") or "Scene"),
            text=str(data.get("text") or ""),
            shot_prompt=str(data.get("shot_prompt") or ""),
            asset_ids=[str(x) for x in (data.get("asset_ids") or []) if x],
            duration=float(data["duration"]) if data.get("duration") not in (None, "") else None,
            narration_path=data.get("narration_path"),
            timestamps=list(data.get("timestamps") or []),
            beats=beats,
        )

    @classmethod
    def from_script(cls, scene: ScriptScene) -> SceneState:
        return cls(id=scene.id, title=scene.title, text=scene.text, shot_prompt=scene.shot_prompt)


@dataclass
class MontageProject:
    name: str
    script: str = ""
    scenes: list[SceneState] = field(default_factory=list)
    engine: str = "kokoro"
    voice: str | None = "am_fenrir"
    aspect: str = "16:9"
    resolution: str = "1080p"
    fps: int = 24
    grade: str = "steel_blue_night"
    grain: bool = True
    burn_subs: bool = True
    music_asset_id: str | None = None
    watermark: str | None = None
    intro_text: str | None = None
    outro_text: str | None = None
    character_id: str | None = None
    cast: list[str] = field(default_factory=list)
    style_id: str | None = None
    image_provider: str = "openrouter"
    image_model: str | None = None
    video_provider: str = "openrouter"
    video_model: str | None = None
    polish_model: str | None = None
    storyboard_model: str | None = None
    vision_model: str | None = None
    narration_path: str | None = None
    srt_path: str | None = None
    last_render_path: str | None = None
    created_at: str = ""
    updated_at: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["scenes"] = [scene.to_dict() for scene in self.scenes]
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MontageProject:
        scenes = [SceneState.from_dict(item) for item in data.get("scenes") or [] if isinstance(item, dict)]
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        payload = {k: v for k, v in data.items() if k in known and k != "scenes"}
        payload["scenes"] = scenes
        payload.setdefault("name", "untitled")
        return cls(**payload)


class ProjectStore:
    def __init__(self, paths: Paths) -> None:
        self.paths = paths

    """Each project is its own folder: project.json (script, scenes, settings and preferences)
    plus hero/ — a frozen copy of the character confirmed for the project."""

    def folder_for(self, name: str) -> Path:
        return self.paths.projects_dir / slugify(name)

    def path_for(self, name: str) -> Path:
        return self.folder_for(name) / "project.json"

    def hero_dir(self, name: str) -> Path:
        return self.folder_for(name) / "hero"

    def cast_dir(self, name: str, character_id: str) -> Path:
        if not character_id or character_id in (".", "..") or re.search(r"[\\/]", character_id):
            raise ValidationFailed("Невалиден герой.")
        return self.folder_for(name) / "cast" / character_id

    def _migrate_legacy(self) -> None:
        """Older versions kept one <slug>.json per project; move each into its own folder."""
        self.paths.projects_dir.mkdir(parents=True, exist_ok=True)
        for legacy in sorted(self.paths.projects_dir.glob("*.json")):
            try:
                target = self.path_for(legacy.stem)
            except ValidationFailed:
                continue
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            legacy.replace(target)

    def list(self) -> list[dict[str, Any]]:
        self._migrate_legacy()
        items = []
        for folder in sorted(self.paths.projects_dir.iterdir()):
            if not (folder / "project.json").is_file():
                continue
            try:
                project = self.load(folder.name)
            except Exception:
                continue
            hero = self.hero_summary(project.name)
            items.append(
                {
                    "name": project.name,
                    "scenes": len(project.scenes),
                    "updated_at": project.updated_at,
                    "engine": project.engine,
                    "aspect": project.aspect,
                    "style_id": project.style_id,
                    "hero": hero,
                    "path": str(self.path_for(project.name)),
                }
            )
        return items

    def hero_summary(self, name: str) -> dict[str, Any] | None:
        folder = self.hero_dir(name)
        if not (folder / "meta.yaml").is_file():
            return None
        import yaml

        raw = yaml.safe_load((folder / "meta.yaml").read_text(encoding="utf-8")) or {}
        images = [img for img in raw.get("images") or [] if (folder / img).is_file()]
        return {
            "id": raw.get("id"),
            "name": raw.get("name"),
            "style_id": (raw.get("profile") or {}).get("style_id"),
            "image_count": len(images),
            "image_urls": [f"/api/projects/{slugify(name)}/hero/images/{i}" for i in range(len(images))],
        }

    def load(self, name: str) -> MontageProject:
        path = self.path_for(name)
        legacy = self.paths.projects_dir / f"{slugify(name)}.json"
        if not path.is_file() and legacy.is_file():
            self._migrate_legacy()
        if not path.is_file():
            raise AtelierError(f"Project '{slugify(name)}' not found.", code="not_found", status_code=404)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValidationFailed(f"Could not read project file: {exc}") from exc
        if not isinstance(data, dict):
            raise ValidationFailed("Project file is not a JSON object.")
        return MontageProject.from_dict(data)

    def save(self, project: MontageProject) -> MontageProject:
        slugify(project.name)
        project.updated_at = _now()
        project.created_at = project.created_at or project.updated_at
        path = self.path_for(project.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(project.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return project

    def delete(self, name: str) -> None:
        import shutil

        folder = self.folder_for(name)
        if folder.is_dir():
            shutil.rmtree(folder)
        legacy = self.paths.projects_dir / f"{slugify(name)}.json"
        if legacy.is_file():
            legacy.unlink()

    def lock_hero(self, name: str, source_folder: Path) -> None:
        """Freeze a copy of the character into the project so later catalog edits do not change the series."""
        import shutil

        target = self.hero_dir(name)
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source_folder, target)

    def unlock_hero(self, name: str) -> None:
        import shutil

        target = self.hero_dir(name)
        if target.exists():
            shutil.rmtree(target)

    def lock_cast_member(self, name: str, character_id: str, source_folder: Path) -> None:
        """Freeze a copy of one character into the project's cast (replaces an earlier copy)."""
        import shutil

        target = self.cast_dir(name, character_id)
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source_folder, target)

    def unlock_cast_member(self, name: str, character_id: str) -> None:
        import shutil

        target = self.cast_dir(name, character_id)
        if target.exists():
            shutil.rmtree(target)

    def cast_summary(self, name: str) -> list[dict[str, Any]]:
        """The frozen cast members, in project order: id, name, image count, views and image urls."""
        from app.character_views import view_entries
        from app.consistency import ConsistencyStore

        project = self.load(name)
        reader = ConsistencyStore(self.paths)
        slug = slugify(name)
        items = []
        for character_id in project.cast:
            entity = reader.read_folder(self.cast_dir(name, character_id))
            if entity is None:
                continue
            items.append(
                {
                    "id": entity.id,
                    "name": entity.name,
                    "image_count": len(entity.image_paths),
                    "views": view_entries(entity),
                    "image_urls": [
                        f"/api/projects/{slug}/cast/{entity.id}/images/{i}" for i in range(len(entity.image_paths))
                    ],
                }
            )
        return items

    def upsert(self, payload: dict[str, Any]) -> MontageProject:
        name = slugify(str(payload.get("name") or ""))
        if self.path_for(name).is_file():
            current = self.load(name).to_dict()
            current.update({k: v for k, v in payload.items() if v is not None})
            current["name"] = name
            scenes_in = payload.get("scenes")
            if payload.get("script") and not scenes_in:
                current["scenes"] = [
                    SceneState.from_script(s).to_dict() for s in split_script(str(payload["script"]))
                ]
            elif scenes_in is not None:
                current["scenes"] = scenes_in
            project = MontageProject.from_dict(current)
        else:
            payload = dict(payload)
            payload["name"] = name
            if payload.get("script") and not payload.get("scenes"):
                payload["scenes"] = [SceneState.from_script(s).to_dict() for s in split_script(str(payload["script"]))]
            project = MontageProject.from_dict(payload)
        return self.save(project)


def slugify(name: str) -> str:
    slug = (name or "").strip().lower().replace(" ", "-")
    slug = re.sub(r"[^a-z0-9_-]+", "-", slug).strip("-_")
    if not slug or not _SLUG.match(slug):
        raise ValidationFailed("Project name must be a short slug (letters, numbers, hyphen).")
    return slug
