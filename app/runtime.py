from __future__ import annotations

from dataclasses import dataclass

from dotenv import load_dotenv

from app.db import Database
from app.paths import Paths
from app.providers.registry import ProviderRegistry
from app.secrets import SecretStore
from app.service import JobService
from app.settings_store import SettingsStore
from app.worker import JobWorker


@dataclass
class Runtime:
    paths: Paths
    secrets: SecretStore
    settings: SettingsStore
    db: Database
    registry: ProviderRegistry
    service: JobService
    worker: JobWorker


def build_runtime(
    *,
    root=None,
    extra_providers=None,
    skip_disk_providers: bool = False,
    include_openrouter: bool = True,
    load_env: bool = True,
) -> Runtime:
    paths = Paths.from_env(root)
    if load_env and paths.env_file.is_file():
        load_dotenv(paths.env_file, override=False)
    paths.ensure()
    secrets = SecretStore(paths)
    settings = SettingsStore(paths)
    db = Database(paths.db_path)
    registry = ProviderRegistry(
        paths,
        secrets,
        extra_providers=extra_providers,
        skip_disk_providers=skip_disk_providers,
        include_openrouter=include_openrouter,
    )
    service = JobService(paths, db, registry, settings)
    worker = JobWorker(db, registry, service, settings)
    return Runtime(
        paths=paths,
        secrets=secrets,
        settings=settings,
        db=db,
        registry=registry,
        service=service,
        worker=worker,
    )
