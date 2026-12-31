"""Whisper transcription job: stores transcripts in the media index and, on request, embeds them in the videos."""

from __future__ import annotations

import asyncio
import dataclasses
import os
from pathlib import Path
from typing import Any, cast

from ...ai.transcribe import TranscriptionResult
from ...constants import VIDEO_FILE_EXTENSIONS
from ...contracts import SubtitleCue, SubtitleTrack, TranscribeRequest
from ...index_db import VideoFileNotFoundError, VideoIndexDoc, index_hash_func
from ...jobs import JobCanceled, JobContext, PermanentJobError
from ...jobs.repository import LeaseLostError
from ...video.ffmpeg import FFMPEGError, ffinput, ffmpeg, ffoutput
from ...video.ffmpeg.core.errors import ProbeError
from ...video.ffmpeg.core.probe import probe_dict
from ...video.subtitles import STORED_TRANSCRIPT_INDEX, WHISPER_TRACK_TITLE, cues_to_srt
from ..errors import PathOutsideRootError
from ..paths import resolve_allowed_source
from .handlers import Result, _Base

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
    title = _track_title(model)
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


def _track_title(model: str) -> str:
    return f"{WHISPER_TRACK_TITLE} ({model})"


def whisper_track(result: TranscriptionResult, model: str) -> SubtitleTrack:
    """The transcript as a subtitle track that only exists in the database."""
    return SubtitleTrack(
        index=STORED_TRANSCRIPT_INDEX,
        title=_track_title(model),
        language=result.language,
        codec="whisper",
        is_default=False,
        is_forced=False,
        cues=[
            SubtitleCue(start=max(0, s.start), end=max(0, s.end), text=s.text.strip())
            for s in result.segments
            if s.text.strip()
        ],
    )


@dataclasses.dataclass(frozen=True)
class _Work:
    """A video to process, with the stored transcript to embed if Whisper doesn't have to run again."""

    source: Path
    file_hash: str
    stored: SubtitleTrack | None = None


class _ModelLoadError(Exception):
    """Whisper can't be loaded, which fails the whole job rather than only the video it was needed for."""


class TranscribeHandler(_Base):
    """Transcribe gallery videos into the media index; only `embed` requests modify the video files."""

    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, TranscribeRequest)
        targets = await self._gallery_targets(req.directory or ".") if req.in_gallery else [self._source(req)]
        if req.embed:
            async with self._locked(ctx, targets, exclusive=True):
                result = await self._run(job_id, req, ctx)
                result["reindex"] = await self._reindex_all(targets, ctx, 95, 100)
        else:
            # Scan first: transcripts are stored on indexed videos, and embedded subtitles make Whisper unnecessary.
            async with self._locked(ctx, targets, exclusive=True):
                reindex = await self._reindex_all(targets, ctx, 0, 5)
            async with self._locked(ctx, targets, exclusive=False):
                result = await self._run(job_id, req, ctx)
            result["reindex"] = reindex
        await self.deps.records.set_result(job_id, result)
        return None

    async def _run(self, job_id: str, req: TranscribeRequest, ctx: JobContext) -> Result:
        videos = await self._gallery_source(req) if req.in_gallery else self._videos(req)
        if not videos:
            raise PermanentJobError(
                "No supported videos were found in the selected source.",
                code="no_videos",
            )
        record = await self.deps.records.get(job_id)
        saved = dict(record.result) if record is not None and record.result else {}
        completed = set(cast(list[str], saved.get("completed_files", [])))
        if recovered := await self._recover_pending(saved, completed, ctx):
            completed.add(recovered)

        result: Result = {
            "video": req.video,
            "directory": req.directory,
            "recursive": req.recursive,
            "model": req.model,
            "embed": req.embed,
            "files": len(videos),
            "completed_files": sorted(completed),
            "skipped_files": list(cast(list[str], saved.get("skipped_files", []))),
            "segments": int(saved.get("segments", 0)),
            "warnings": list(cast(list[str], saved.get("warnings", []))),
            "pending_file": None,
        }
        for key in ("language", "subtitle_codec"):
            if key in saved:
                result[key] = saved[key]
        finished = completed | set(cast(list[str], result["skipped_files"]))
        work = await self._plan(
            [video for video in videos if self._rel(video) not in finished], req, result, ctx
        )
        await self.deps.records.set_result(job_id, result)

        async with self.deps.accelerator.model_user():
            # Identical files share one index entry, so they are only transcribed once.
            transcribed: dict[str, SubtitleTrack] = {}
            for index, item in enumerate(work, start=1):
                rel = self._rel(item.source)
                lo = 5 + (index - 1) * 90 / len(work)
                hi = 5 + index * 90 / len(work)
                stage = f"Transcribing {index}/{len(work)}: {rel}"
                await ctx.checkpoint(lo, stage, force=True)
                try:
                    track = item.stored or transcribed.get(item.file_hash)
                    if track is not None:
                        ctx.log(f"[{index}/{len(work)}] Using the stored transcript of {rel}")
                    else:
                        ctx.log(f"[{index}/{len(work)}] Transcribing {rel}")
                        track = await self._transcribe(item, req, ctx, lo, stage)
                        transcribed[item.file_hash] = track
                    if req.embed:
                        if not track.cues:
                            raise PermanentJobError(
                                "Whisper produced no timed subtitle segments.",
                                code="no_transcription",
                            )
                        result["pending_file"] = rel
                        await self.deps.records.set_result(job_id, result)
                        await self._embed(job_id, item.source, track, req.model, ctx, lo, hi)
                        result["subtitle_codec"] = subtitle_codec_for(item.source)
                    elif not track.cues:
                        ctx.log(f"No speech found in {rel}")
                    completed.add(rel)
                    result["completed_files"] = sorted(completed)
                    result["segments"] = int(result["segments"]) + len(track.cues)
                    result["pending_file"] = None
                    result["language"] = track.language
                    await self.deps.records.set_result(job_id, result)
                    await ctx.checkpoint(hi, f"Completed {index}/{len(work)}: {rel}")
                except _ModelLoadError as error:
                    if isinstance(error.__cause__, ImportError):
                        raise PermanentJobError(str(error), code="missing_dependency") from error
                    raise
                except (JobCanceled, LeaseLostError):
                    raise
                except Exception as error:
                    if req.video is not None:
                        raise
                    self._skip(result, rel, f"{type(error).__name__}: {error}", ctx)
                    await self.deps.records.set_result(job_id, result)
                    await ctx.checkpoint(hi, f"Skipped {index}/{len(work)}: {rel}")

        if req.embed and req.video is not None:
            result["subtitle_embedded"] = bool(completed)
        await self.deps.records.set_result(job_id, result)
        return result

    async def _recover_pending(
        self, saved: dict[str, Any], completed: set[str], ctx: JobContext
    ) -> str | None:
        """The file an earlier attempt was embedding when it stopped, if the subtitles did get embedded."""
        pending = cast(str | None, saved.get("pending_file"))
        if not pending or pending in completed:
            return None
        path = self._target(pending)
        try:
            embedded = path.is_file() and await asyncio.to_thread(has_whisper_subtitles, path)
        except (OSError, ProbeError) as error:
            ctx.log(
                f"Could not verify the pending subtitle track for {pending}: "
                f"{type(error).__name__}: {error}"
            )
            return None
        if embedded:
            ctx.log(f"Recovered completed subtitle embedding for {pending}")
            return pending
        return None

    async def _plan(
        self, videos: list[Path], req: TranscribeRequest, result: Result, ctx: JobContext
    ) -> list[_Work]:
        """Decide which videos need work, counting in `result` those that already have a transcript or have no audio."""
        work: list[_Work] = []
        embedded = stored = silent = 0
        for index, source in enumerate(videos, start=1):
            await ctx.checkpoint(None, f"Checking transcripts {index}/{len(videos)}")
            rel = self._rel(source)
            file_hash = await asyncio.to_thread(index_hash_func, source)
            document: VideoIndexDoc | None
            try:
                document = await self.deps.index.videos.find_by_hash(file_hash)
            except VideoFileNotFoundError:
                document = None
            track = document.whisper_track if document is not None and not req.overwrite else None
            if req.embed:
                reusable = (
                    track is not None
                    and bool(track.cues)
                    and track.title == _track_title(req.model)
                    and req.language in (None, track.language)
                )
                work.append(_Work(source, file_hash, track if reusable else None))
            elif document is None:
                error = "the video could not be indexed"
                if req.video is not None:
                    raise PermanentJobError(f"Can't transcribe {rel}: {error}.", code="not_indexed")
                self._skip(result, rel, error, ctx)
            elif not req.overwrite and any(t.cues for t in document.subtitle_tracks):
                embedded += 1
                ctx.log(f"{rel}: using its embedded subtitles")
            elif track is not None:
                stored += 1
                ctx.log(f"{rel}: already transcribed")
            elif not document.probe.audio_streams:
                silent += 1
                ctx.log(f"{rel}: has no audio")
            else:
                work.append(_Work(source, file_hash))
        if not req.embed:
            result["already_embedded"] = embedded
            result["already_transcribed"] = stored
            result["without_audio"] = silent
        return work

    @staticmethod
    def _skip(result: Result, rel: str, reason: str, ctx: JobContext) -> None:
        warning = f"{rel}: {reason}"
        cast(list[str], result["warnings"]).append(warning)
        cast(list[str], result["skipped_files"]).append(rel)
        result["pending_file"] = None
        ctx.log(f"Skipped {warning}")

    async def _load_model(self, name: str, ctx: JobContext, percent: float) -> Any:
        from ...ai.transcribe import load_openai_whisper_model

        ctx.log(f"Loading Whisper model {name}")
        await ctx.checkpoint(percent, f"Loading Whisper {name}", force=True)
        try:
            return await ctx.run_in_thread(load_openai_whisper_model, name)
        except ImportError as e:
            raise _ModelLoadError(
                f"Transcription needs the 'transcribe' extra on the worker (pip install 'mediatools[transcribe]'): {e}"
            ) from e
        except Exception as e:
            raise _ModelLoadError(f"Could not load Whisper model {name}: {e}") from e

    async def _transcribe(
        self, item: _Work, req: TranscribeRequest, ctx: JobContext, percent: float, stage: str
    ) -> SubtitleTrack:
        """Run Whisper and store the transcript right away, so it survives a failed embed.

        Jobs take turns on the GPU per video, so that a short job doesn't wait for all videos of a long one.
        """
        from ...ai.transcribe import transcribe_video_with_model

        async def waiting() -> None:
            await ctx.checkpoint(percent, f"{stage} (waiting for another job using the GPU)", force=True)

        async def load(name: str) -> Any:
            return await self._load_model(name, ctx, percent)

        async with self.deps.accelerator.model(req.model, load, on_wait=waiting) as model:
            await ctx.checkpoint(percent, stage, force=True)
            transcription = await ctx.run_in_thread(
                transcribe_video_with_model, model, item.source, language=req.language
            )
        track = whisper_track(transcription, req.model)
        try:
            await self.deps.index.videos.set_whisper_track(item.file_hash, track)
        except VideoFileNotFoundError:
            if not req.embed:
                raise
            ctx.log(f"{self._rel(item.source)} is not indexed yet; its transcript is only embedded")
        return track

    async def _embed(
        self,
        job_id: str,
        source: Path,
        track: SubtitleTrack,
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
            await asyncio.to_thread(srt.write_text, cues_to_srt(track.cues), "utf-8")
            ctx.log(
                f"Embedding {len(track.cues)} subtitle segments in {self._display(source)}"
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
                    language=track.language,
                )
            except FFMPEGError as e:
                raise PermanentJobError(
                    "FFmpeg could not embed the Whisper subtitles into the video.",
                    code="subtitle_mux_failed",
                ) from e
        finally:
            await asyncio.to_thread(srt.unlink, missing_ok=True)
            await asyncio.to_thread(temporary_output.unlink, missing_ok=True)

    def _source(self, request: TranscribeRequest) -> Path:
        """The selected folder, or the folder of the selected video."""
        source_name = request.video or request.directory
        assert source_name is not None
        try:
            source = resolve_allowed_source(source_name, self.deps.libraries.roots)
        except PathOutsideRootError as e:
            raise PermanentJobError(
                "Only videos inside a library can be transcribed.",
                code="invalid_source",
            ) from e
        if request.video is not None:
            if not source.is_file():
                raise PermanentJobError(
                    f"Video not found: {request.video}", code="not_found"
                )
            return source.parent
        if not source.is_dir():
            raise PermanentJobError(
                f"Directory not found: {request.directory}", code="not_found"
            )
        return source

    async def _gallery_source(self, request: TranscribeRequest) -> list[Path]:
        directory = request.directory or "."
        if request.recursive:
            videos = await self._gallery_videos(directory)
        else:
            entries = await self.deps.tree.children(self.deps.libraries.gallery_path(directory))
            videos = [Path(e.file) for e in entries if e.kind == "video" and e.file is not None]
        return sorted((v for v in videos if self._supported(v, request)), key=self._rel)

    @staticmethod
    def _supported(video: Path, request: TranscribeRequest) -> bool:
        return video.suffix.lower() in (SUPPORTED_SUFFIXES if request.embed else set(VIDEO_FILE_EXTENSIONS) - {".webp"})

    def _videos(self, request: TranscribeRequest) -> list[Path]:
        folder = self._source(request)
        if request.video is not None:
            return [folder / Path(request.video).name]
        candidates = folder.rglob("*") if request.recursive else folder.glob("*")
        return sorted(
            (
                path
                for path in candidates
                if path.is_file() and self._supported(path, request)
            ),
            key=self._rel,
        )
