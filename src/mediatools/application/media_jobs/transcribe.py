"""Whisper transcription job that embeds soft subtitles in a gallery video."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, cast

from ...ai.transcribe import TranscriptionResult
from ...contracts import TranscribeRequest
from ...jobs import JobContext, PermanentJobError
from ...video.ffmpeg import FFMPEGError, ffinput, ffmpeg, ffoutput
from ...video.ffmpeg.core.errors import ProbeError
from ...video.ffmpeg.core.probe import probe_dict
from ..errors import PathOutsideRootError
from ..paths import resolve_allowed_source
from .handlers import Result, _Base

WHISPER_TRACK_TITLE = "Mediatools Whisper transcription"
SUPPORTED_SUFFIXES = {".mp4", ".mov", ".mkv"}


def subtitle_codec_for(video: Path) -> str:
    """Return the text-subtitle codec supported by the output container."""
    suffix = video.suffix.lower()
    if suffix in {".mp4", ".mov"}:
        return "mov_text"
    if suffix == ".mkv":
        return "subrip"
    raise PermanentJobError(
        f"Unsupported video container: {video.suffix or '(none)'}",
        code="unsupported_container",
    )


def _streams(video: Path) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], probe_dict(video)["streams"])


def has_whisper_subtitles(video: Path) -> bool:
    """Check whether the container already has a MediaTools Whisper track."""
    for stream in _streams(video):
        if stream.get("codec_type") != "subtitle":
            continue
        tags = cast(dict[str, Any], stream.get("tags") or {})
        if any(
            str(tags.get(key, "")).startswith(WHISPER_TRACK_TITLE)
            for key in ("title", "handler_name")
        ):
            return True
    return False


def embed_subtitles(
    video: Path,
    srt: Path,
    temporary_output: Path,
    *,
    model: str,
    language: str,
) -> None:
    """Mux SRT subtitles into a temporary container, replacing a prior Whisper track."""
    if video.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise PermanentJobError(
            f"Unsupported video container: {video.suffix or '(none)'}",
            code="unsupported_container",
        )

    streams = _streams(video)
    maps = ["0"]
    subtitles = [stream for stream in streams if stream.get("codec_type") == "subtitle"]
    removed = 0
    for subtitle_index, stream in enumerate(subtitles):
        tags = cast(dict[str, Any], stream.get("tags") or {})
        if any(
            str(tags.get(key, "")).startswith(WHISPER_TRACK_TITLE)
            for key in ("title", "handler_name")
        ):
            maps.append(f"-0:s:{subtitle_index}")
            removed += 1
    maps.append("1:0")
    new_subtitle_index = len(subtitles) - removed
    codec = subtitle_codec_for(video)
    title = f"{WHISPER_TRACK_TITLE} ({model})"
    output_args = [
        ("c", "copy"),
        ("c:s", codec),
        (f"metadata:s:s:{new_subtitle_index}", f"language={language}"),
        (f"metadata:s:s:{new_subtitle_index}", f"title={title}"),
        (f"metadata:s:s:{new_subtitle_index}", f"handler_name={title}"),
    ]
    command = ffmpeg(
        inputs=[ffinput(video), ffinput(srt)],
        output=ffoutput(
            temporary_output,
            y=True,
            maps=maps,
            map_metadata="0",
            map_chapters="0",
            other_args=output_args,
            movflags="+faststart" if video.suffix.lower() in {".mp4", ".mov"} else None,
        ),
    )
    command.run(check_output_exists=True)
    if not temporary_output.is_file() or temporary_output.stat().st_size == 0:
        raise FFMPEGError(
            f"FFmpeg did not create the subtitle-muxed video: {temporary_output}"
        )
    os.replace(temporary_output, video)


class TranscribeHandler(_Base):
    """Run Whisper once and embed timed subtitles in one or more gallery videos."""

    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, TranscribeRequest)
        target, videos = self._videos(req)
        if not videos:
            raise PermanentJobError(
                "No MP4, MOV, or MKV videos were found in the selected source.",
                code="no_videos",
            )
        async with self._locked(ctx, [target], exclusive=True):
            result = await self._run(job_id, videos, req, ctx)
            result["reindex"] = await self._reindex(target, ctx, 95, 100)
            await self.deps.records.set_result(job_id, result)
        return None

    async def _run(
        self,
        job_id: str,
        videos: list[Path],
        req: TranscribeRequest,
        ctx: JobContext,
    ) -> Result:
        from ...ai.transcribe import (
            load_openai_whisper_model,
            transcribe_video_with_model,
        )

        record = await self.deps.records.get(job_id)
        saved = dict(record.result) if record is not None and record.result else {}
        completed = set(cast(list[str], saved.get("completed_files", [])))
        warnings = list(cast(list[str], saved.get("warnings", [])))
        pending = cast(str | None, saved.get("pending_file"))
        if pending and pending not in completed:
            pending_path = self.deps.root_path / pending
            try:
                embedded = pending_path.is_file() and await asyncio.to_thread(
                    has_whisper_subtitles, pending_path
                )
            except (OSError, ProbeError) as error:
                embedded = False
                ctx.log(
                    f"Could not verify the pending subtitle track for {pending}: "
                    f"{type(error).__name__}: {error}"
                )
            if embedded:
                completed.add(pending)
                ctx.log(f"Recovered completed subtitle embedding for {pending}")

        result: Result = {
            "video": req.video,
            "directory": req.directory,
            "recursive": req.recursive,
            "model": req.model,
            "files": len(videos),
            "completed_files": sorted(completed),
            "skipped_files": list(cast(list[str], saved.get("skipped_files", []))),
            "segments": int(saved.get("segments", 0)),
            "warnings": warnings,
            "pending_file": None,
        }
        for key in ("language", "subtitle_codec", "subtitle_embedded"):
            if key in saved:
                result[key] = saved[key]
        finished = completed | set(cast(list[str], result["skipped_files"]))
        remaining = [video for video in videos if self._rel(video) not in finished]
        if not remaining:
            ctx.log(f"All {len(videos)} videos were completed by an earlier attempt")
            await ctx.checkpoint(95, "Rescanning completed transcriptions", force=True)
            self._set_single_file_result(result, videos, req)
            await self.deps.records.set_result(job_id, result)
            return result

        ctx.log(
            f"Loading Whisper model {req.model} for {len(remaining)} "
            f"remaining video{'s' if len(remaining) != 1 else ''}"
        )
        await ctx.checkpoint(2, f"Loading Whisper {req.model}", force=True)
        try:
            model = await asyncio.to_thread(load_openai_whisper_model, req.model)
        except ImportError as e:
            raise PermanentJobError(
                f"Transcription needs the 'transcribe' extra on the worker "
                f"(pip install 'mediatools[transcribe]'): {e}",
                code="missing_dependency",
            ) from e

        for index, source in enumerate(remaining, start=1):
            rel = self._rel(source)
            lo = 5 + (index - 1) * 90 / len(remaining)
            hi = 5 + index * 90 / len(remaining)
            ctx.log(f"[{index}/{len(remaining)}] Transcribing {rel}")
            await ctx.checkpoint(
                lo, f"Transcribing {index}/{len(remaining)}: {rel}", force=True
            )
            try:
                transcription = await asyncio.to_thread(
                    transcribe_video_with_model,
                    model,
                    source,
                    language=req.language,
                )
                if not transcription.segments or not transcription.to_srt():
                    raise PermanentJobError(
                        "Whisper produced no timed subtitle segments.",
                        code="no_transcription",
                    )

                result["pending_file"] = rel
                await self.deps.records.set_result(job_id, result)
                await self._embed(job_id, source, transcription, req.model, ctx, lo, hi)
                completed.add(rel)
                result["completed_files"] = sorted(completed)
                result["segments"] = int(result["segments"]) + len(
                    transcription.segments
                )
                result["pending_file"] = None
                result["language"] = transcription.language
                result["subtitle_codec"] = subtitle_codec_for(source)
                if req.video is not None:
                    result["subtitle_embedded"] = True
                await self.deps.records.set_result(job_id, result)
                await ctx.checkpoint(hi, f"Completed {index}/{len(remaining)}: {rel}")
            except Exception as error:
                if req.video is not None:
                    raise
                warning = f"{rel}: {type(error).__name__}: {error}"
                warnings.append(warning)
                skipped_files = cast(list[str], result["skipped_files"])
                if rel not in skipped_files:
                    skipped_files.append(rel)
                result["warnings"] = warnings
                result["pending_file"] = None
                ctx.log(f"Skipped {warning}")
                await self.deps.records.set_result(job_id, result)
                await ctx.checkpoint(hi, f"Skipped {index}/{len(remaining)}: {rel}")

        self._set_single_file_result(result, videos, req)
        await self.deps.records.set_result(job_id, result)
        return result

    async def _embed(
        self,
        job_id: str,
        source: Path,
        transcription: TranscriptionResult,
        model: str,
        ctx: JobContext,
        lo: float,
        hi: float,
    ) -> None:
        token = job_id[:8]
        srt = source.with_name(f".{source.stem}.{token}.tmp.srt")
        temporary_output = source.with_name(
            f".{source.stem}.{token}.subtitled.tmp{source.suffix}"
        )
        try:
            await asyncio.to_thread(srt.write_text, transcription.to_srt(), "utf-8")
            ctx.log(
                f"Embedding {len(transcription.segments)} subtitle segments in {self._display(source)}"
            )
            await ctx.checkpoint(
                lo + (hi - lo) * 0.8,
                "Embedding subtitle track",
                force=True,
            )
            try:
                await asyncio.to_thread(
                    embed_subtitles,
                    source,
                    srt,
                    temporary_output,
                    model=model,
                    language=transcription.language,
                )
            except FFMPEGError as e:
                raise PermanentJobError(
                    "FFmpeg could not embed the Whisper subtitles into the video.",
                    code="subtitle_mux_failed",
                ) from e
        finally:
            await asyncio.to_thread(srt.unlink, missing_ok=True)
            await asyncio.to_thread(temporary_output.unlink, missing_ok=True)

    def _videos(self, request: TranscribeRequest) -> tuple[Path, list[Path]]:
        source_name = request.video or request.directory
        assert source_name is not None
        try:
            source = resolve_allowed_source(source_name, (self.deps.root_path,))
        except PathOutsideRootError as e:
            raise PermanentJobError(
                "Transcription updates source videos in place and only gallery paths are allowed.",
                code="invalid_source",
            ) from e
        if request.video is not None:
            if not source.is_file():
                raise PermanentJobError(
                    f"Video not found: {request.video}", code="not_found"
                )
            return source.parent, [source]
        if not source.is_dir():
            raise PermanentJobError(
                f"Directory not found: {request.directory}", code="not_found"
            )
        candidates = source.rglob("*") if request.recursive else source.glob("*")
        videos = sorted(
            (
                path
                for path in candidates
                if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
            ),
            key=lambda path: str(path.relative_to(self.deps.root_path)),
        )
        return source, videos

    @staticmethod
    def _set_single_file_result(
        result: Result,
        videos: list[Path],
        request: TranscribeRequest,
    ) -> None:
        if request.video is None or len(videos) != 1:
            return
        result["subtitle_embedded"] = bool(result["completed_files"])
