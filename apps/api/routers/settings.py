from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from mediatools.contracts import (
    DatabaseView,
    DocumentPage,
    ErrorResponse,
    FlowCacheClearView,
    SettingsUpdate,
    SettingsView,
)
from mediatools.jobs import JobStatus

from ..dependencies import DatabaseDep, MediaJobsDep, SettingsAdminDep
from ..settings import TEMPLATES_DIR

router = APIRouter(tags=["settings"])


@router.get("/api/settings")
async def get_settings(admin: SettingsAdminDep) -> SettingsView:
    return await admin.view()


@router.patch("/api/settings", responses={422: {"model": ErrorResponse}})
async def update_settings(body: SettingsUpdate, admin: SettingsAdminDep) -> SettingsView:
    '''Change the settings in the body and leave the others alone. Changes apply immediately, without a restart.'''
    return await admin.update(body)


@router.delete(
    "/api/settings/flow-cache",
    responses={409: {"model": ErrorResponse}},
)
async def clear_flow_cache(
    admin: SettingsAdminDep,
    media_jobs: MediaJobsDep,
) -> FlowCacheClearView:
    '''Clear the configured particle-simulation cache after no jobs are waiting to use it.'''
    active = 0
    for status in (JobStatus.QUEUED, JobStatus.RUNNING):
        page = await media_jobs.list(status=status, kind="optical_flow", limit=1)
        active += page.total
    if active:
        raise HTTPException(
            status_code=409,
            detail="Wait for queued and running particle-simulation jobs to finish before clearing the cache.",
        )
    return await admin.clear_flow_cache()


@router.get("/api/database")
async def get_database_overview(database: DatabaseDep) -> DatabaseView:
    return await database.overview()


@router.get("/api/database/{collection}", responses={404: {"model": ErrorResponse}})
async def get_documents(
    collection: str,
    database: DatabaseDep,
    prefix: Annotated[str, Query(max_length=1000, description="Only documents whose `_id` or `path_str` starts with this text.")] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DocumentPage:
    '''Read documents of one collection. The database can't be changed here.'''
    return await database.documents(collection, prefix, limit, offset)


@router.get("/admin", include_in_schema=False)
@router.get("/settings", include_in_schema=False)
async def settings_page() -> FileResponse:
    return FileResponse(TEMPLATES_DIR / "settings.html", media_type="text/html")
