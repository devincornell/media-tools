from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Annotated, Never, TypeVar

from fastapi import Depends, Request

from mediatools.application import (
    AuthService,
    BrowserService,
    ContentMetadataService,
    DatabaseService,
    FavoriteService,
    FolderFavoriteService,
    GalleryHistoryService,
    GalleryIssueService,
    GalleryService,
    LibraryHealthService,
    LibraryService,
    PlaylistService,
    SettingsService,
    TelemetryService,
)
from mediatools.application.disk_layout import DiskLayoutService
from mediatools.application.editor import EditorService
from mediatools.application.folder_picker import FolderPicker
from mediatools.application.gallery_tree import GalleryTree
from mediatools.application.media_jobs import MediaJobService
from mediatools.application.studio import StudioService
from mediatools.application.studio.ai import StudioAIService
from mediatools.application.uploads import UploadService
from mediatools.contracts import GalleryHistoryPage, JobConfigView
from mediatools.jobs import JobManager

from .rendering import PageRenderer


async def refresh_shared_state(request: Request) -> None:
    '''Runs before every request, so libraries and settings changed by another process apply immediately.'''
    state = request.app.state
    await asyncio.gather(state.libraries.refresh(), state.settings.refresh())


def get_library_admin(request: Request) -> LibraryService:
    return request.app.state.library_admin


def get_settings_admin(request: Request) -> SettingsService:
    return request.app.state.settings_admin


def get_database(request: Request) -> DatabaseService:
    return request.app.state.database


def get_gallery(request: Request) -> GalleryService:
    return request.app.state.gallery


def get_gallery_tree(request: Request) -> GalleryTree:
    return request.app.state.gallery_tree


def get_disk_layout(request: Request) -> DiskLayoutService:
    return request.app.state.disk_layout


def get_browser(request: Request) -> BrowserService:
    return request.app.state.browser


def get_favorites(request: Request) -> FavoriteService:
    return request.app.state.favorites


def get_folder_favorites(request: Request) -> FolderFavoriteService:
    return request.app.state.folder_favorites


def get_playlists(request: Request) -> PlaylistService:
    return request.app.state.playlists


def get_picker(request: Request) -> FolderPicker:
    return request.app.state.picker


def get_uploads(request: Request) -> UploadService:
    return request.app.state.uploads


def get_renderer(request: Request) -> PageRenderer:
    return request.app.state.renderer


def get_job_manager(request: Request) -> JobManager:
    return request.app.state.job_manager


def get_media_jobs(request: Request) -> MediaJobService:
    return request.app.state.media_jobs


def get_job_config(request: Request) -> JobConfigView:
    state = request.app.state
    return JobConfigView(
        copy_source_roots=[str(p) for p in state.settings.copy_source_roots],
        worker_enabled=state.settings_admin.run_worker,
        flow_cache_path=str(state.settings.flow_cache_path),
    )


def get_studio(request: Request) -> StudioService:
    return request.app.state.studio


def get_studio_ai(request: Request) -> StudioAIService:
    return request.app.state.studio_assistant.current()


def get_editor(request: Request) -> EditorService:
    return request.app.state.editor


def get_telemetry(request: Request) -> TelemetryService:
    return request.app.state.telemetry


def get_gallery_history(request: Request) -> GalleryHistoryService | _NoGalleryHistory:
    return getattr(request.app.state, "gallery_history", _NO_GALLERY_HISTORY)


def get_gallery_issues(request: Request) -> GalleryIssueService:
    return request.app.state.gallery_issues


def get_library_health(request: Request) -> LibraryHealthService:
    return request.app.state.library_health


def get_content_metadata(request: Request) -> ContentMetadataService:
    return request.app.state.content_metadata


def get_auth(request: Request) -> AuthService:
    return request.app.state.auth


GalleryDep = Annotated[GalleryService, Depends(get_gallery)]
LibraryAdminDep = Annotated[LibraryService, Depends(get_library_admin)]
SettingsAdminDep = Annotated[SettingsService, Depends(get_settings_admin)]
DatabaseDep = Annotated[DatabaseService, Depends(get_database)]
GalleryTreeDep = Annotated[GalleryTree, Depends(get_gallery_tree)]
DiskLayoutDep = Annotated[DiskLayoutService, Depends(get_disk_layout)]
BrowserDep = Annotated[BrowserService, Depends(get_browser)]
FavoritesDep = Annotated[FavoriteService, Depends(get_favorites)]
FolderFavoritesDep = Annotated[FolderFavoriteService, Depends(get_folder_favorites)]
PlaylistsDep = Annotated[PlaylistService, Depends(get_playlists)]
PickerDep = Annotated[FolderPicker, Depends(get_picker)]
UploadDep = Annotated[UploadService, Depends(get_uploads)]
RendererDep = Annotated[PageRenderer, Depends(get_renderer)]
JobManagerDep = Annotated[JobManager, Depends(get_job_manager)]
MediaJobsDep = Annotated[MediaJobService, Depends(get_media_jobs)]
JobConfigDep = Annotated[JobConfigView, Depends(get_job_config)]
StudioDep = Annotated[StudioService, Depends(get_studio)]
StudioAIDep = Annotated[StudioAIService, Depends(get_studio_ai)]
EditorDep = Annotated[EditorService, Depends(get_editor)]
TelemetryDep = Annotated[TelemetryService, Depends(get_telemetry)]
Result = TypeVar("Result")


class _NoGalleryHistory:
    async def record_change(
        self,
        action: str,
        change: Callable[[], Awaitable[Result]],
        description: str = "",
        **actor: object,
    ) -> tuple[Result, None]:
        return await change(), None

    async def history(self, limit: int = 100, offset: int = 0) -> GalleryHistoryPage:
        return GalleryHistoryPage(items=[], total=0)

    async def rollback(self, history_id: str) -> Never:
        raise RuntimeError("Gallery history is unavailable because the application is not fully started.")


_NO_GALLERY_HISTORY = _NoGalleryHistory()
GalleryHistoryDep = Annotated[
    GalleryHistoryService | _NoGalleryHistory, Depends(get_gallery_history)
]
GalleryIssuesDep = Annotated[GalleryIssueService, Depends(get_gallery_issues)]
LibraryHealthDep = Annotated[LibraryHealthService, Depends(get_library_health)]
ContentMetadataDep = Annotated[ContentMetadataService, Depends(get_content_metadata)]
AuthDep = Annotated[AuthService, Depends(get_auth)]
