from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from mediatools.application import (
    AuthenticationRequiredError,
    AuthNotConfiguredError,
    AuthSetupCompleteError,
    CollectionNotFoundError,
    DirectoryNotIndexedError,
    GalleryConflictError,
    GraphConflictError,
    GraphNotFoundError,
    InvalidCredentialsError,
    InvalidGalleryChangeError,
    InvalidJobRequestError,
    InvalidLibraryError,
    InvalidProjectError,
    InvalidSettingError,
    LibraryConflictError,
    LibraryNotFoundError,
    MediaFileNotFoundError,
    PathOutsideRootError,
    PermissionDeniedError,
    PlaylistConflictError,
    PlaylistNotFoundError,
    PlaylistTooLongError,
    ProjectConflictError,
    ProjectNotFoundError,
    StudioAIError,
    StudioAIUnavailableError,
    UploadError,
    UserConflictError,
    UserNotFoundError,
)
from mediatools.contracts import ErrorResponse
from mediatools.index_db import GalleryBusyError
from mediatools.jobs import JobNotFoundError
from mediatools.video.ffmpeg.filtergraph import (
    FFmpegUnavailableError,
    UnknownFilterError,
)


def _error(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=ErrorResponse(detail=detail).model_dump())


async def _not_found(request: Request, exc: Exception) -> JSONResponse:
    return _error(404, str(exc))


async def _outside_root(request: Request, exc: Exception) -> JSONResponse:
    # Same response as a missing file so probing can't distinguish the two.
    return _error(404, "Not found")


async def _invalid_request(request: Request, exc: Exception) -> JSONResponse:
    return _error(422, str(exc))


async def _upload_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, UploadError)
    return _error(exc.status_code, str(exc))


async def _conflict(request: Request, exc: Exception) -> JSONResponse:
    return _error(409, str(exc))


async def _unavailable(request: Request, exc: Exception) -> JSONResponse:
    return _error(503, str(exc))


async def _bad_gateway(request: Request, exc: Exception) -> JSONResponse:
    return _error(502, str(exc))


async def _unauthorized(request: Request, exc: Exception) -> JSONResponse:
    return _error(401, str(exc))


async def _forbidden(request: Request, exc: Exception) -> JSONResponse:
    return _error(403, str(exc))


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DirectoryNotIndexedError, _not_found)
    app.add_exception_handler(MediaFileNotFoundError, _not_found)
    app.add_exception_handler(PathOutsideRootError, _outside_root)
    app.add_exception_handler(JobNotFoundError, _not_found)
    app.add_exception_handler(InvalidGalleryChangeError, _invalid_request)
    app.add_exception_handler(GalleryConflictError, _conflict)
    app.add_exception_handler(GalleryBusyError, _unavailable)
    app.add_exception_handler(InvalidJobRequestError, _invalid_request)
    app.add_exception_handler(InvalidLibraryError, _invalid_request)
    app.add_exception_handler(InvalidSettingError, _invalid_request)
    app.add_exception_handler(CollectionNotFoundError, _not_found)
    app.add_exception_handler(LibraryConflictError, _conflict)
    app.add_exception_handler(LibraryNotFoundError, _not_found)
    app.add_exception_handler(UploadError, _upload_error)
    app.add_exception_handler(GraphNotFoundError, _not_found)
    app.add_exception_handler(PlaylistNotFoundError, _not_found)
    app.add_exception_handler(PlaylistConflictError, _conflict)
    app.add_exception_handler(PlaylistTooLongError, _invalid_request)
    app.add_exception_handler(ProjectNotFoundError, _not_found)
    app.add_exception_handler(ProjectConflictError, _conflict)
    app.add_exception_handler(InvalidProjectError, _invalid_request)
    app.add_exception_handler(UnknownFilterError, _not_found)
    app.add_exception_handler(GraphConflictError, _conflict)
    app.add_exception_handler(FFmpegUnavailableError, _unavailable)
    app.add_exception_handler(StudioAIUnavailableError, _unavailable)
    app.add_exception_handler(StudioAIError, _bad_gateway)
    app.add_exception_handler(AuthenticationRequiredError, _unauthorized)
    app.add_exception_handler(InvalidCredentialsError, _unauthorized)
    app.add_exception_handler(PermissionDeniedError, _forbidden)
    app.add_exception_handler(AuthNotConfiguredError, _unavailable)
    app.add_exception_handler(AuthSetupCompleteError, _conflict)
    app.add_exception_handler(UserConflictError, _conflict)
    app.add_exception_handler(UserNotFoundError, _not_found)
