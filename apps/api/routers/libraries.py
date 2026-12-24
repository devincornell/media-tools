from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import FileResponse

from mediatools.contracts import (
    ErrorResponse,
    LibraryAdded,
    LibraryAddRequest,
    LibraryList,
    LibraryRemoved,
)

from ..dependencies import LibraryAdminDep
from ..settings import TEMPLATES_DIR

router = APIRouter(tags=["libraries"])

_ERRORS: dict[int | str, dict[str, Any]] = {409: {"model": ErrorResponse}}


@router.get("/api/libraries")
async def list_libraries(admin: LibraryAdminDep) -> LibraryList:
    return await admin.list()


@router.post("/api/libraries", status_code=201, responses={**_ERRORS, 422: {"model": ErrorResponse}})
async def add_library(body: LibraryAddRequest, admin: LibraryAdminDep) -> LibraryAdded:
    '''Make an existing folder a library and, by default, queue the job that indexes it.'''
    return await admin.add(body)


@router.delete("/api/libraries/{name}", responses={**_ERRORS, 404: {"model": ErrorResponse}})
async def remove_library(name: str, admin: LibraryAdminDep) -> LibraryRemoved:
    '''Take a library out of the index. No file is changed or deleted.'''
    return await admin.remove(name)


@router.get("/libraries", include_in_schema=False)
async def libraries_page() -> FileResponse:
    return FileResponse(TEMPLATES_DIR / "libraries.html", media_type="text/html")
