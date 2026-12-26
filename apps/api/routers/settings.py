from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse

from mediatools.contracts import (
    DatabaseView,
    DocumentPage,
    ErrorResponse,
    SettingsUpdate,
    SettingsView,
)

from ..dependencies import DatabaseDep, SettingsAdminDep
from ..settings import TEMPLATES_DIR

router = APIRouter(tags=["settings"])


@router.get("/api/settings")
async def get_settings(admin: SettingsAdminDep) -> SettingsView:
    return await admin.view()


@router.patch("/api/settings", responses={422: {"model": ErrorResponse}})
async def update_settings(body: SettingsUpdate, admin: SettingsAdminDep) -> SettingsView:
    '''Change the settings in the body and leave the others alone. Changes apply immediately, without a restart.'''
    return await admin.update(body)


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
