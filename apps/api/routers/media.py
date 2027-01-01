from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response

from mediatools.contracts import (
    CombinedTranscripts,
    ErrorResponse,
    SubtitleTrack,
    SubtitleTrackPage,
    TranscriptsRequest,
)
from mediatools.video.ffmpeg import FFMPEGError
from mediatools.video.subtitles import (
    WHISPER_TRACK_TITLE,
    cues_to_webvtt,
    discover_subtitle_tracks,
    preferred_track,
)
from mediatools.video.subtitles import (
    extract_webvtt as extract_webvtt_sync,
)

from ..dependencies import GalleryDep

router = APIRouter(tags=["media"])
logger = logging.getLogger(__name__)

VIDEO_MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
}

@router.get("/file/{file_path:path}", response_class=FileResponse)
async def file_endpoint(file_path: str, gallery: GalleryDep) -> FileResponse:
    # Another file can get this path at any moment, so browsers have to ask each time.
    return FileResponse(await gallery.media_file(file_path), headers={"Cache-Control": "no-cache"})


@router.get("/video/{video_path:path}", response_class=FileResponse)
async def video_endpoint(
    video_path: str, request: Request, gallery: GalleryDep, v: str | None = None,
) -> FileResponse:
    '''Stream a gallery video. Browsers keep it for a year if `v` identifies its content, such as with its hash.'''
    path = await gallery.media_file(video_path)
    auth = getattr(request.app.state, "auth", None)
    cache = "no-cache"
    if v:
        cache = "private, max-age=31536000" if auth is not None and auth.enforcement_enabled else "public, max-age=31536000"
    return _video_response(path, cache)


@router.get("/disk/{disk_path:path}", response_class=FileResponse)
async def disk_file_endpoint(disk_path: str, gallery: GalleryDep) -> FileResponse:
    '''A file by its place on disk (`<library>/<path>`), as used by jobs and the file browser.'''
    path = gallery.file_on_disk(disk_path)
    if path.suffix.lower() in VIDEO_MEDIA_TYPES:
        return _video_response(path, "no-cache")
    return FileResponse(path, headers={"Cache-Control": "no-cache"})


def _video_response(path: Path, cache_control: str) -> FileResponse:
    # FileResponse handles Range requests (206 / 416) itself.
    return FileResponse(
        path,
        media_type=VIDEO_MEDIA_TYPES.get(path.suffix.lower(), "video/mp4"),
        headers={"Cache-Control": cache_control},
    )


def _subtitle_tracks(video: Path) -> list[SubtitleTrack]:
    return discover_subtitle_tracks(video)


def _whisper_subtitle_index(video: Path) -> int | None:
    for track in _subtitle_tracks(video):
        if track.title.startswith(WHISPER_TRACK_TITLE):
            return track.index
    return None


async def _extract_webvtt(video: Path, stream_index: int) -> str:
    try:
        return await asyncio.to_thread(extract_webvtt_sync, video, stream_index)
    except FFMPEGError as error:
        logger.exception("Could not extract subtitles from %s", video)
        raise HTTPException(
            status_code=500,
            detail="Could not extract subtitles.",
        ) from error


async def _available_subtitle_tracks(
    video_path: str, video: Path, gallery: GalleryDep
) -> tuple[list[SubtitleTrack], bool]:
    indexed = await gallery.indexed_subtitle_tracks(video_path)
    if indexed is not None:
        return indexed, True
    return await asyncio.to_thread(_subtitle_tracks, video), False


@router.get(
    "/api/subtitle-tracks/{video_path:path}",
    responses={404: {"model": ErrorResponse}},
)
async def subtitle_tracks_endpoint(
    video_path: str,
    gallery: GalleryDep,
    response: Response,
) -> SubtitleTrackPage:
    """List a video's stored transcripts, or its embedded text subtitle tracks if it was not indexed yet."""
    video = await gallery.media_file(video_path)
    response.headers["Cache-Control"] = "no-store"
    tracks, _ = await _available_subtitle_tracks(video_path, video, gallery)
    return SubtitleTrackPage(items=tracks)


@router.get("/subtitles/{video_path:path}", response_class=Response)
async def subtitle_endpoint(
    video_path: str,
    gallery: GalleryDep,
    stream: int | None = None,
) -> Response:
    """Return a stored transcript, or an embedded text subtitle track, as browser-compatible WebVTT."""
    video = await gallery.media_file(video_path)
    tracks, stored_in_database = await _available_subtitle_tracks(
        video_path, video, gallery
    )
    available_indexes = {track.index for track in tracks}
    if stream is not None and stream not in available_indexes:
        raise HTTPException(status_code=404, detail="Subtitle track not found.")
    preferred = preferred_track(tracks)
    stream_index = stream if stream is not None or preferred is None else preferred.index
    if stream_index is None:
        raise HTTPException(
            status_code=404, detail="This video has no extractable text subtitle track."
        )
    track = next(track for track in tracks if track.index == stream_index)
    webvtt = track.webvtt or (
        cues_to_webvtt(track.cues) if track.cues else None
    )
    if stored_in_database and webvtt is None:
        raise HTTPException(
            status_code=404,
            detail="The stored subtitle track has no transcript payload.",
        )
    return Response(
        webvtt
        if webvtt is not None
        else await _extract_webvtt(video, stream_index),
        media_type="text/vtt",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/api/transcripts", responses={404: {"model": ErrorResponse}})
async def combined_transcripts_endpoint(body: TranscriptsRequest, gallery: GalleryDep) -> CombinedTranscripts:
    '''Combine the stored transcripts of videos, and of all videos beneath folders, into one text.'''
    return await gallery.combined_transcripts(body.paths)


@router.get("/thumb/{file_hash}", response_class=FileResponse)
async def thumb_endpoint(file_hash: str, gallery: GalleryDep, request: Request) -> Response:
    path = gallery.thumbnail_file(file_hash)
    # Browsers have to ask each time, or they would keep showing a thumbnail that has been regenerated.
    response = FileResponse(path, stat_result=path.stat(), headers={"Cache-Control": "no-cache"})
    if response.headers["etag"] in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers={k: response.headers[k] for k in ("etag", "cache-control")})
    return response
