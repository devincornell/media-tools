from __future__ import annotations

import dataclasses

from pymongo.asynchronous.database import AsyncDatabase

from mediatools.application import (
    BrowserService,
    FavoriteService,
    FolderFavoriteService,
    GalleryService,
    TelemetryService,
)
from mediatools.application.folder_picker import FolderPicker
from mediatools.application.media_jobs import (
    MediaJobDeps,
    MediaJobService,
    build_handlers,
)
from mediatools.application.studio import StudioService, build_studio_handlers
from mediatools.application.studio.ai import StudioAIService
from mediatools.application.uploads import UploadService
from mediatools.index_db import (
    FavoriteCollection,
    FilterGraphCollection,
    MediaIndexDB,
    MediaJobCollection,
    TelemetryCollection,
)
from mediatools.jobs import JobManager, JobWorker, MongoJobLogStore, MongoJobRepository
from mediatools.video.ffmpeg.filtergraph import FilterCatalog

from .settings import ServerConfig


@dataclasses.dataclass(frozen=True)
class Services:
    gallery: GalleryService
    favorites: FavoriteService
    folder_favorites: FolderFavoriteService
    browser: BrowserService
    picker: FolderPicker
    uploads: UploadService
    job_manager: JobManager
    media_jobs: MediaJobService
    studio: StudioService
    studio_ai: StudioAIService
    telemetry: TelemetryService
    worker: JobWorker


async def build_services(config: ServerConfig, database: AsyncDatabase) -> Services:
    '''Composition root shared by the API server and the standalone worker.'''
    index = await MediaIndexDB.from_client(database)  # type: ignore[arg-type]
    repo = MongoJobRepository.from_database(database)
    await repo.create_indexes()
    log_store = MongoJobLogStore.from_database(database)
    await log_store.create_indexes()
    records = MediaJobCollection.from_database(database)
    favorites = FavoriteCollection.from_database(database)
    favorite_folders = FavoriteCollection.from_database(database, collection_name="favorite_folders")
    graphs = FilterGraphCollection.from_database(database)
    await graphs.create_indexes()
    telemetry_store = TelemetryCollection.from_database(database)
    await telemetry_store.create_indexes()
    # Jobs are scoped to the gallery root they operate on.
    manager = JobManager(repo, scope_id=str(config.root_path), log_store=log_store)
    deps = MediaJobDeps(
        root_path=config.root_path,
        thumb_path=config.thumb_path,
        copy_source_roots=config.copy_source_roots,
        index=index,
        records=records,
        favorite_folders=favorite_folders,
        flow_cache_path=config.flow_cache_path,
    )
    media_jobs = MediaJobService(
        root_path=config.root_path,
        copy_source_roots=config.copy_source_roots,
        flow_cache_path=config.flow_cache_path,
        jobs=manager,
        records=records,
    )
    studio = StudioService(
        root_path=config.root_path,
        source_roots=config.copy_source_roots,
        catalog=FilterCatalog(),
        store=graphs,
        jobs=manager,
        records=records,
        media_jobs=media_jobs,
    )
    return Services(
        gallery=GalleryService(
            root_path=config.root_path,
            thumb_path=config.thumb_path,
            max_clip_duration=config.max_clip_duration,
            dirs=index.dirs,
            videos=index.videos,
            favorites=favorites,
            favorite_folders=favorite_folders,
        ),
        favorites=FavoriteService(store=favorites, videos=index.videos),
        folder_favorites=FolderFavoriteService(root_path=config.root_path, store=favorite_folders, dirs=index.dirs),
        browser=BrowserService(root_path=config.root_path, dirs=index.dirs),
        picker=FolderPicker(gallery_root=config.root_path, source_roots=config.copy_source_roots),
        uploads=UploadService(root_path=config.root_path),
        job_manager=manager,
        media_jobs=media_jobs,
        studio=studio,
        studio_ai=StudioAIService.from_gemini(studio, config.gemini_api_key),
        telemetry=TelemetryService(root_path=config.root_path, store=telemetry_store),
        worker=JobWorker(
            repo,
            {**build_handlers(deps), **build_studio_handlers(deps)},
            scope_id=manager.scope_id,
            logs=log_store,
            lease_seconds=config.job_lease_seconds,
            concurrency=config.worker_concurrency,
        ),
    )
