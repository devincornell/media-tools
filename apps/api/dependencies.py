from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from mediatools.application import (
    BrowserService,
    FavoriteService,
    FolderFavoriteService,
    GalleryService,
    LibraryService,
    TelemetryService,
)
from mediatools.application.folder_picker import FolderPicker
from mediatools.application.media_jobs import MediaJobService
from mediatools.application.studio import StudioService
from mediatools.application.studio.ai import StudioAIService
from mediatools.application.uploads import UploadService
from mediatools.contracts import JobConfigView
from mediatools.jobs import JobManager

from .rendering import PageRenderer


async def refresh_libraries(request: Request) -> None:
    '''Runs before every request, so libraries changed by another process apply immediately.'''
    await request.app.state.libraries.refresh()


def get_library_admin(request: Request) -> LibraryService:
    return request.app.state.library_admin


def get_gallery(request: Request) -> GalleryService:
    return request.app.state.gallery


def get_browser(request: Request) -> BrowserService:
    return request.app.state.browser


def get_favorites(request: Request) -> FavoriteService:
    return request.app.state.favorites


def get_folder_favorites(request: Request) -> FolderFavoriteService:
    return request.app.state.folder_favorites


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
    return request.app.state.job_config


def get_studio(request: Request) -> StudioService:
    return request.app.state.studio


def get_studio_ai(request: Request) -> StudioAIService:
    return request.app.state.studio_ai


def get_telemetry(request: Request) -> TelemetryService:
    return request.app.state.telemetry


GalleryDep = Annotated[GalleryService, Depends(get_gallery)]
LibraryAdminDep = Annotated[LibraryService, Depends(get_library_admin)]
BrowserDep = Annotated[BrowserService, Depends(get_browser)]
FavoritesDep = Annotated[FavoriteService, Depends(get_favorites)]
FolderFavoritesDep = Annotated[FolderFavoriteService, Depends(get_folder_favorites)]
PickerDep = Annotated[FolderPicker, Depends(get_picker)]
UploadDep = Annotated[UploadService, Depends(get_uploads)]
RendererDep = Annotated[PageRenderer, Depends(get_renderer)]
JobManagerDep = Annotated[JobManager, Depends(get_job_manager)]
MediaJobsDep = Annotated[MediaJobService, Depends(get_media_jobs)]
JobConfigDep = Annotated[JobConfigView, Depends(get_job_config)]
StudioDep = Annotated[StudioService, Depends(get_studio)]
StudioAIDep = Annotated[StudioAIService, Depends(get_studio_ai)]
TelemetryDep = Annotated[TelemetryService, Depends(get_telemetry)]
