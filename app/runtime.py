from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from dotenv import load_dotenv

from app.consistency import ConsistencyStore
from app.db import Database
from app.ffmpeg_util import Ffmpeg
from app.gallery import Gallery
from app.image_service import ImageService
from app.montage import MontageService
from app.paths import Paths
from app.llm import JsonLLM
from app.polish import PolishHelper
from app.providers.image_registry import ImageRegistry
from app.providers.registry import ProviderRegistry
from app.secrets import SecretStore
from app.service import JobService
from app.settings_store import SettingsStore
from app.tts.registry import TTSRegistry
from app.worker import JobWorker
from app.writers.engine import WritersRoom
from app.writers.runner import SeriesRunner
from app.joiner import ClipJoiner
from app.model_catalog import ModelCatalog
from app.writers.store import SeriesStore


@dataclass
class Runtime:
    paths: Paths
    secrets: SecretStore
    settings: SettingsStore
    db: Database
    registry: ProviderRegistry
    image_registry: ImageRegistry
    gallery: Gallery
    consistency: ConsistencyStore
    service: JobService
    image_service: ImageService
    tts: TTSRegistry
    ffmpeg: Ffmpeg
    montage: MontageService
    worker: JobWorker
    series: SeriesStore
    writers: WritersRoom
    series_runner: SeriesRunner
    model_catalog: ModelCatalog
    joiner: ClipJoiner
    musicvideo: Any = None
    publisher: Any = None


def build_runtime(
    *,
    root=None,
    extra_providers=None,
    extra_image_providers=None,
    skip_disk_providers: bool = False,
    include_openrouter: bool = True,
    include_fal: bool = True,
    load_env: bool = True,
    extra_tts=None,
    ffmpeg_runner=None,
    polish_fn=None,
    llm_fn=None,
) -> Runtime:
    paths = Paths.from_env(root)
    if load_env and paths.env_file.is_file():
        load_dotenv(paths.env_file, override=False)
    paths.ensure()
    secrets = SecretStore(paths)
    settings = SettingsStore(paths)
    db = Database(paths.db_path)
    gallery = Gallery(paths, db)
    consistency = ConsistencyStore(paths)
    consistency.ensure_presets()
    registry = ProviderRegistry(
        paths,
        secrets,
        extra_providers=extra_providers,
        skip_disk_providers=skip_disk_providers,
        include_openrouter=include_openrouter,
        include_fal=include_fal,
    )
    image_registry = ImageRegistry(
        paths,
        secrets,
        extra_providers=extra_image_providers,
        skip_disk_providers=skip_disk_providers,
        include_openrouter=include_openrouter,
    )
    service = JobService(paths, db, registry, settings, gallery=gallery, consistency=consistency)
    image_service = ImageService(paths, db, image_registry, settings, gallery, consistency, service)
    tts = TTSRegistry(secrets, extra=extra_tts)
    ffmpeg = Ffmpeg(runner=ffmpeg_runner)
    polish = PolishHelper(secrets, polish_fn=polish_fn)
    llm = JsonLLM(secrets, chat_fn=llm_fn)
    montage = MontageService(paths, db, gallery, tts, ffmpeg, service, image_service, polish, llm=llm)
    worker = JobWorker(db, registry, service, settings, gallery=gallery, montage=montage)
    series = SeriesStore(paths)
    # The writers room shares Montage's model client (cloud or local ollama: models).
    writers = WritersRoom(paths, series, llm, consistency, settings)
    writers.analyzer.ffmpeg = ffmpeg  # reference videos are probed with the same ffmpeg as Montage
    series_runner = SeriesRunner(series, writers)
    runtime = Runtime(
        paths=paths,
        secrets=secrets,
        settings=settings,
        db=db,
        registry=registry,
        image_registry=image_registry,
        gallery=gallery,
        consistency=consistency,
        service=service,
        image_service=image_service,
        tts=tts,
        ffmpeg=ffmpeg,
        montage=montage,
        worker=worker,
        series=series,
        writers=writers,
        series_runner=series_runner,
        model_catalog=ModelCatalog(paths),
        joiner=ClipJoiner(paths, gallery, ffmpeg),
    )
    from app.musicvideo.service import MusicVideoService

    runtime.musicvideo = MusicVideoService(runtime)
    from app.publish import Publisher

    runtime.publisher = Publisher(runtime)
    montage.on_final_render = runtime.publisher.publish
    return runtime
