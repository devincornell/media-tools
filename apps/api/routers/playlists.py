from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import FileResponse

from mediatools.contracts import (
    ErrorResponse,
    PlaylistAdded,
    PlaylistAddRequest,
    PlaylistCreateRequest,
    PlaylistList,
    PlaylistOrderRequest,
    PlaylistRemoveRequest,
    PlaylistSummary,
    PlaylistUpdateRequest,
    PlaylistView,
)

from ..dependencies import PlaylistsDep
from ..settings import TEMPLATES_DIR

router = APIRouter(tags=["playlists"])
api = "/api/playlists"

_NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"model": ErrorResponse}}
_CONFLICT: dict[int | str, dict[str, Any]] = {**_NOT_FOUND, 409: {"model": ErrorResponse}}


@router.get("/playlists", include_in_schema=False)
@router.get("/playlists/{playlist_id}", include_in_schema=False)
async def playlists_page() -> FileResponse:
    return FileResponse(TEMPLATES_DIR / "playlists.html", media_type="text/html")


@router.get(api)
async def list_playlists(
    playlists: PlaylistsDep,
    contains: Annotated[str | None, Query(description="Video hash; reports for each playlist whether it has this video.")] = None,
) -> PlaylistList:
    return await playlists.list_all(contains)


@router.post(api, status_code=201, responses=_CONFLICT)
async def create_playlist(body: PlaylistCreateRequest, playlists: PlaylistsDep) -> PlaylistSummary:
    '''Create a playlist, optionally with videos in it.'''
    return await playlists.create(body)


@router.get(f"{api}/{{playlist_id}}", responses=_NOT_FOUND)
async def get_playlist(playlist_id: str, playlists: PlaylistsDep) -> PlaylistView:
    return await playlists.get(playlist_id)


@router.patch(f"{api}/{{playlist_id}}", responses=_CONFLICT)
async def update_playlist(playlist_id: str, body: PlaylistUpdateRequest, playlists: PlaylistsDep) -> PlaylistSummary:
    '''Change the name or description.'''
    return await playlists.update(playlist_id, body)


@router.delete(f"{api}/{{playlist_id}}", status_code=204, responses=_NOT_FOUND)
async def delete_playlist(playlist_id: str, playlists: PlaylistsDep) -> None:
    '''Delete a playlist. Its videos are not touched.'''
    await playlists.delete(playlist_id)


@router.post(f"{api}/{{playlist_id}}/duplicate", status_code=201, responses=_CONFLICT)
async def duplicate_playlist(playlist_id: str, playlists: PlaylistsDep) -> PlaylistSummary:
    return await playlists.duplicate(playlist_id)


@router.post(f"{api}/{{playlist_id}}/items", responses=_CONFLICT)
async def add_playlist_items(playlist_id: str, body: PlaylistAddRequest, playlists: PlaylistsDep) -> PlaylistAdded:
    '''Append videos, or every video beneath folders. A video is only ever in a playlist once.'''
    return await playlists.add(playlist_id, body)


@router.post(f"{api}/{{playlist_id}}/items/remove", responses=_CONFLICT)
async def remove_playlist_items(playlist_id: str, body: PlaylistRemoveRequest, playlists: PlaylistsDep) -> PlaylistSummary:
    return await playlists.remove(playlist_id, body)


@router.put(f"{api}/{{playlist_id}}/order", responses=_CONFLICT)
async def reorder_playlist(playlist_id: str, body: PlaylistOrderRequest, playlists: PlaylistsDep) -> PlaylistSummary:
    return await playlists.reorder(playlist_id, body)


@router.get(f"{api}/{{playlist_id}}/export.m3u8", response_class=Response, responses=_NOT_FOUND)
async def export_playlist(playlist_id: str, playlists: PlaylistsDep, request: Request) -> Response:
    '''The playlist as an M3U file that streams from this server, e.g. for VLC.'''
    name, text = await playlists.export_m3u(playlist_id, str(request.base_url))
    return Response(
        text,
        media_type="application/vnd.apple.mpegurl",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}.m3u8"},
    )
