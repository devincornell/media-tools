from __future__ import annotations

import dataclasses
import os

from pymongo.asynchronous.database import AsyncDatabase

from mediatools.application import (
    AuthService,
    BrowserService,
    ContentMetadataService,
    DatabaseService,
    DiskLayoutService,
    FavoriteService,
    FolderFavoriteService,
    GalleryHistoryService,
    GalleryIssueService,
    GalleryService,
    GalleryTree,
    Libraries,
    LibraryHealthService,
    LibraryService,
    LiveSettings,
    PlaylistService,
    SettingsService,
    TelemetryService,
)
from mediatools.application.editor import EditorService, build_editor_handlers
from mediatools.application.folder_picker import FolderPicker
from mediatools.application.media_jobs import (
    MediaJobDeps,
    MediaJobService,
    build_handlers,
)
from mediatools.application.studio import StudioService, build_studio_handlers
from mediatools.application.studio.ai import StudioAssistant
from mediatools.application.uploads import UploadService
from mediatools.index_db import (
    ContentMetadataCollection,
    FavoriteCollection,
    FilterGraphCollection,
    GalleryHistoryCollection,
    GalleryIssueCollection,
    GalleryTreeCollection,
    LibraryCollection,
    LibraryHealthCollection,
    MediaIndexDB,
    MediaJobCollection,
    MongoAuthStore,
    PlaylistCollection,
    ProjectCollection,
    SettingsCollection,
    TelemetryCollection,
)
from mediatools.jobs import JobManager, JobWorker, MongoJobLogStore, MongoJobRepository
from mediatools.video.ffmpeg.filtergraph import FilterCatalog

from .first_start import prepare_database, prepare_library_database
from .settings import ServerConfig

# All libraries of a database share one job queue.
JOB_SCOPE = "libraries"


def refuse_root_user() -> None:
    if os.geteuid() == 0:
        raise RuntimeError("Media Tools refuses to run as root. Start the server and worker as a non-root user.")


@dataclasses.dataclass(frozen=True)
class Services:
    settings: LiveSettings
    settings_admin: SettingsService
    database: DatabaseService
    libraries: Libraries
    library_admin: LibraryService
    gallery: GalleryService
    gallery_tree: GalleryTree
    disk_layout: DiskLayoutService
    favorites: FavoriteService
    folder_favorites: FolderFavoriteService
    playlists: PlaylistService
    browser: BrowserService
    picker: FolderPicker
    uploads: UploadService
    job_manager: JobManager
    media_jobs: MediaJobService
    studio: StudioService
    studio_assistant: StudioAssistant
    editor: EditorService
    telemetry: TelemetryService
    gallery_history: GalleryHistoryService
    gallery_issues: GalleryIssueService
    library_health: LibraryHealthService
    content_metadata: ContentMetadataService
    auth: AuthService
    worker: JobWorker


async def build_services(config: ServerConfig, database: AsyncDatabase) -> Services:
    '''Composition root shared by the API server and the standalone worker.'''
    refuse_root_user()

    index = await MediaIndexDB.from_client(database)  # type: ignore[arg-type]
    repo = MongoJobRepository.from_database(database)
    await repo.create_indexes()
    log_store = MongoJobLogStore.from_database(database)
    await log_store.create_indexes()
    records = MediaJobCollection.from_database(database)
    favorites = FavoriteCollection.from_database(database)
    favorite_folders = FavoriteCollection.from_database(database, collection_name="favorite_folders")
    playlist_store = PlaylistCollection.from_database(database)
    await playlist_store.create_indexes()
    graphs = FilterGraphCollection.from_database(database)
    await graphs.create_indexes()
    telemetry_store = TelemetryCollection.from_database(database)
    await telemetry_store.create_indexes()
    history_store = GalleryHistoryCollection.from_database(database)
    await history_store.create_indexes()
    issue_store = GalleryIssueCollection.from_database(database)
    await issue_store.create_indexes()
    health_store = LibraryHealthCollection.from_database(database)
    await health_store.create_indexes()
    metadata_store = ContentMetadataCollection.from_database(database)
    await metadata_store.create_indexes()
    auth_store = MongoAuthStore.from_database(database)
    await auth_store.create_indexes()
    library_store = LibraryCollection.from_database(database)
    await library_store.create_indexes()
    settings_store = SettingsCollection.from_database(database)
    await prepare_database(database, settings_store, library_store, repo, JOB_SCOPE)
    settings = LiveSettings(store=settings_store, environment_gemini_api_key=config.gemini_api_key)
    await settings.refresh()
    libraries = Libraries(store=library_store)
    await libraries.refresh()
    tree_store = GalleryTreeCollection.from_database(database)
    await tree_store.create_indexes()
    tree = GalleryTree(libraries=libraries, store=tree_store, dirs=index.dirs, favorites=favorite_folders)
    await tree.ensure()
    manager = JobManager(repo, scope_id=JOB_SCOPE, log_store=log_store)
    deps = MediaJobDeps(
        libraries=libraries,
        settings=settings,
        index=index,
        records=records,
        favorite_folders=favorite_folders,
        tree=tree,
    )
    media_jobs = MediaJobService(
        libraries=libraries,
        settings=settings,
        jobs=manager,
        records=records,
        tree=tree,
    )
    catalog = FilterCatalog()
    studio = StudioService(
        libraries=libraries,
        settings=settings,
        catalog=catalog,
        store=graphs,
        jobs=manager,
        records=records,
        media_jobs=media_jobs,
    )
    gallery = GalleryService(
        libraries=libraries,
        settings=settings,
        tree=tree,
        videos=index.videos,
        favorites=favorites,
        favorite_folders=favorite_folders,
    )
    gallery_history = GalleryHistoryService(tree=tree, store=history_store)
    gallery_issues = GalleryIssueService(tree=tree, store=issue_store)
    content_metadata = ContentMetadataService(store=metadata_store)
    library_health = LibraryHealthService(
        tree=tree,
        store=health_store,
        issues=issue_store,
        metadata=metadata_store,
    )
    auth = AuthService(
        store=auth_store,
        enforce=lambda: settings.values.auth_required,
    )
    return Services(
        settings=settings,
        settings_admin=SettingsService(
            settings=settings, store=settings_store, allowed_roots=config.allowed_roots, run_worker=config.run_worker,
        ),
        database=DatabaseService(database),
        libraries=libraries,
        library_admin=LibraryService(
            libraries=libraries,
            store=library_store,
            allowed_roots=config.allowed_roots,
            dirs=index.dirs,
            tree=tree,
            jobs=manager,
            records=records,
            media_jobs=media_jobs,
            after_add=lambda: prepare_library_database(database, library_store, repo, JOB_SCOPE),
        ),
        gallery=gallery,
        gallery_tree=tree,
        disk_layout=DiskLayoutService(libraries=libraries, tree=tree),
        favorites=FavoriteService(store=favorites, videos=index.videos),
        folder_favorites=FolderFavoriteService(libraries=libraries, store=favorite_folders, tree=tree),
        playlists=PlaylistService(
            store=playlist_store, tree=tree, videos=index.videos, gallery=gallery,
        ),
        browser=BrowserService(libraries=libraries, dirs=index.dirs),
        picker=FolderPicker(libraries=libraries, settings=settings, allowed_roots=config.allowed_roots),
        uploads=UploadService(libraries=libraries),
        job_manager=manager,
        media_jobs=media_jobs,
        studio=studio,
        studio_assistant=StudioAssistant(studio, settings),
        editor=EditorService(
            store=ProjectCollection.from_database(database),
            tree=tree,
            videos=index.videos,
            gallery=gallery,
            graphs=studio,
            catalog=catalog,
            libraries=libraries,
            jobs=manager,
            records=records,
        ),
        telemetry=TelemetryService(libraries=libraries, store=telemetry_store),
        gallery_history=gallery_history,
        gallery_issues=gallery_issues,
        library_health=library_health,
        content_metadata=content_metadata,
        auth=auth,
        worker=JobWorker(
            repo,
            {**build_handlers(deps), **build_studio_handlers(deps), **build_editor_handlers(deps, catalog)},
            scope_id=manager.scope_id,
            logs=log_store,
            lease_seconds=settings.values.job_lease_seconds,
            concurrency=settings.values.worker_concurrency,
            limits=settings.worker_limits,
        ),
    )
