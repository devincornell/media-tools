from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, cast

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response

from mediatools.application.media_jobs.transcribe import WHISPER_TRACK_TITLE
from mediatools.video.ffmpeg.core.probe import probe_dict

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
    return FileResponse(gallery.media_file(file_path))


@router.get("/video/{video_path:path}", response_class=FileResponse)
async def video_endpoint(video_path: str, gallery: GalleryDep) -> FileResponse:
    # FileResponse handles Range requests (206 / 416) itself.
    path = gallery.media_file(video_path)
    return FileResponse(
        path,
        media_type=VIDEO_MEDIA_TYPES.get(path.suffix.lower(), "video/mp4"),
        headers={"Cache-Control": "public, max-age=31536000"},
    )


def _whisper_subtitle_index(video: Path) -> int | None:
    for stream in cast(list[dict[str, Any]], probe_dict(video)["streams"]):
        if stream.get("codec_type") != "subtitle":
            continue
        tags = cast(dict[str, Any], stream.get("tags") or {})
        if any(
            str(tags.get(key, "")).startswith(WHISPER_TRACK_TITLE)
            for key in ("title", "handler_name")
        ):
            return cast(int, stream["index"])
    return None


async def _extract_webvtt(video: Path, stream_index: int) -> str:
    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(video),
        "-map",
        f"0:{stream_index}",
        "-c:s",
        "webvtt",
        "-f",
        "webvtt",
        "pipe:1",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        logger.error("Could not extract subtitles from %s: %s", video, stderr.decode(errors="replace").strip())
        raise HTTPException(
            status_code=500,
            detail="Could not extract subtitles.",
        )
    return stdout.decode("utf-8")


@router.get("/subtitles/{video_path:path}", response_class=Response)
async def subtitle_endpoint(video_path: str, gallery: GalleryDep) -> Response:
    """Extract the embedded Whisper track as browser-compatible WebVTT."""
    video = gallery.media_file(video_path)
    stream_index = await asyncio.to_thread(_whisper_subtitle_index, video)
    if stream_index is None:
        raise HTTPException(status_code=404, detail="This video has no Whisper subtitle track.")
    return Response(
        await _extract_webvtt(video, stream_index),
        media_type="text/vtt",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/thumb/{file_hash}", response_class=FileResponse)
async def thumb_endpoint(file_hash: str, gallery: GalleryDep) -> FileResponse:
    return FileResponse(gallery.thumbnail_file(file_hash))
