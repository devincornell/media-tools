from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime
import logging
import os
import shutil
import typing
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Sequence
from pathlib import Path

import pydantic
import pymongo.errors

from ...contracts import (
    CleanupRequest,
    CompilationRequest,
    ConvertMp4Request,
    DeleteItemRequest,
    MontageRequest,
    MoveItemRequest,
    MoveRequest,
    ReindexRequest,
    ThumbnailsRequest,
)
from ...index_db import (
    MediaDirIndexDoc,
    MediaDirIndexNotFoundError,
    MediaIndexDB,
    MediaJobCollection,
    MediaJobRecord,
    VideoFileNotFoundError,
    VideoIndexDoc,
    index_hash_func,
)
from ...jobs import JobContext, JobHandler, PermanentJobError
from ...mediadir import MediaDir
from ...video.ffmpeg import (
    FFMPEGError,
    JoinClip,
    JoinMismatchError,
    JoinPlan,
    create_montage,
    encode_segment,
    ffinput,
    ffmpeg,
    ffoutput,
    join_segments,
    make_animated_thumb,
    plan_join,
    probe_join_clip,
    segment_frames,
    verify_join,
)
from ...video.ffmpeg.core.probe import probe
from ...video.subtitles import extract_subtitle_tracks
from ...video.video_file import VideoFile
from ..errors import MediaFileNotFoundError, PathOutsideRootError
from ..gallery_tree import GalleryTree
from ..libraries import Libraries, library_folder_problem
from ..paths import resolve_allowed_source
from ..site_settings import LiveSettings
from . import fileops
from .accelerator import Accelerator
from .locks import PathLocks
from .types import (
    APPLY_LAYOUT,
    CLEANUP,
    COMPILATION,
    CONVERT_MP4,
    DELETE_ITEM,
    MONTAGE,
    MOVE,
    MOVE_ITEM,
    OPTICAL_FLOW,
    REINDEX,
    THUMBNAILS,
    TRANSCRIBE,
)

logger = logging.getLogger(__name__)

MAX_LISTED = 500
VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".m4v"}

Result = dict[str, pydantic.JsonValue]
Req = typing.TypeVar("Req", bound=pydantic.BaseModel)
Item = typing.TypeVar("Item")


class PathFavoriteStore(typing.Protocol):
    async def move_prefix(self, old: str, new: str) -> int: ...
    async def remove_prefix(self, key: str) -> int: ...


@dataclasses.dataclass(frozen=True)
class MediaJobDeps:
    libraries: Libraries
    settings: LiveSettings
    index: MediaIndexDB
    records: MediaJobCollection
    favorite_folders: PathFavoriteStore
    tree: GalleryTree
    locks: PathLocks = dataclasses.field(default_factory=PathLocks)
    accelerator: Accelerator = dataclasses.field(default_factory=Accelerator)


def _span(lo: float, hi: float, done: int, total: int) -> float:
    return lo + (hi - lo) * (done / total if total else 1.0)


def _capped(items: Iterable[str]) -> list[pydantic.JsonValue]:
    return [item for _, item in zip(range(MAX_LISTED), items)]


async def _bounded(
    items: list[Item],
    worker: Callable[[Item], Coroutine[typing.Any, typing.Any, None]],
    limit: int,
    ctx: JobContext,
    progress: Callable[[int], tuple[float, str]],
) -> None:
    '''Run `worker` over `items` with at most `limit` in flight, checkpointing after each completion.'''
    pending: set[asyncio.Task[None]] = set()
    queue = list(reversed(items))
    finished = 0
    try:
        while queue or pending:
            while queue and len(pending) < limit:
                pending.add(asyncio.create_task(worker(queue.pop())))
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
            finished += len(done)
            await ctx.checkpoint(*progress(finished))
    finally:
        for task in pending:
            task.cancel()


def merge_rescans(rescans: Sequence[Result]) -> Result:
    '''One rescan result in the shape of a single `_reindex`, for a job that rescanned several folders.'''
    if len(rescans) == 1:
        return rescans[0]
    merged: Result = {}
    for result in rescans:
        for key, value in result.items():
            if isinstance(value, int):
                merged[key] = typing.cast(int, merged.get(key, 0)) + value
            elif isinstance(value, list):
                merged[key] = _capped([*typing.cast(list[str], merged.get(key, [])), *typing.cast(list[str], value)])
    if subtitles := [typing.cast(Result, r["subtitles"]) for r in rescans if "subtitles" in r]:
        merged["subtitles"] = merge_rescans(subtitles)
    return merged


class _Base:
    def __init__(self, deps: MediaJobDeps):
        self.deps = deps

    async def _load(self, job_id: str, model: type[Req]) -> Req:
        return model.model_validate((await self._record(job_id)).params)

    async def _record(self, job_id: str) -> MediaJobRecord:
        # Libraries and settings may have been changed by the web server since the last job.
        await self.deps.libraries.refresh()
        await self.deps.settings.refresh()
        record = await self.deps.records.get(job_id)
        if record is None:
            raise PermanentJobError(f"No media job record for {job_id}", code="missing_record")
        return record

    def _target(self, rel: str) -> Path:
        try:
            return self.deps.libraries.resolve_available(rel)
        except PathOutsideRootError as e:
            raise PermanentJobError(str(e), code="invalid_path") from e

    def _targets(self, rel: str, ctx: JobContext) -> tuple[list[Path], list[str]]:
        '''Folders a folder-wide job works on: the one at `rel`, or at the top level every library that is reachable
        now, with a warning for each one that isn't (its index entries are left alone).'''
        if not self.deps.libraries.is_top(rel):
            path = self._target(rel)
            if not path.is_dir():
                raise PermanentJobError(f"Directory not found: {rel}", code="not_found")
            return [path], []
        found = [r for r in self.deps.libraries.items if r.path.is_dir()]
        warnings = [f"Library {r.name} was skipped: {r.path} is not available." for r in self.deps.libraries.items if r not in found]
        for warning in warnings:
            ctx.log(warning)
        if not found:
            raise PermanentJobError("No library is available.", code="not_found")
        return [r.path for r in found], warnings

    async def _gallery_targets(self, path: str) -> list[Path]:
        '''The folders on disk that hold what a gallery folder shows.'''
        try:
            folders = await self.deps.tree.disk_folders(path)
        except (PathOutsideRootError, MediaFileNotFoundError) as e:
            raise PermanentJobError(str(e), code="not_found") from e
        if not folders:
            raise PermanentJobError(f"Nothing in {path} is on disk.", code="not_found")
        return folders

    async def _gallery_videos(self, path: str) -> list[Path]:
        '''The files of the videos a gallery folder shows, in it and beneath it.'''
        files = [Path(e.file) for e in await self.deps.tree.beneath(path, ["video"]) if e.file is not None]
        return await asyncio.to_thread(lambda: sorted(f for f in files if f.is_file()))

    def _rel(self, path: Path) -> str:
        return self.deps.libraries.rel(path)

    def _display(self, path: Path) -> str:
        return str(path) if self.deps.libraries.find(path) is None else self._rel(path)

    @contextlib.asynccontextmanager
    async def _locked(self, ctx: JobContext, paths: Sequence[Path], *, exclusive: bool) -> AsyncIterator[None]:
        '''Serialize with other jobs in this process touching overlapping folders (unless both only read).'''
        announced = False

        async def waiting(blocker: Path) -> None:
            nonlocal announced
            if not announced:
                ctx.log(f"Waiting for another job working on {self._display(blocker)}")
                announced = True
            await ctx.checkpoint(None, f"Waiting for job on {self._display(blocker)}", force=True)

        async with self.deps.locks.hold(paths, exclusive=exclusive, on_wait=waiting):
            if announced:
                ctx.log("Resuming")
            yield

    async def _scan(self, path: Path, ctx: JobContext) -> MediaDir:
        if not path.is_dir():
            raise PermanentJobError(f"Directory not found: {self._rel(path)}", code="not_found")
        ctx.log(f"Listing files in {self._rel(path)} ...")
        await ctx.checkpoint(0, f"Listing files in {self._rel(path)}", force=True)
        mdir = await asyncio.to_thread(MediaDir.from_path, path)
        ctx.log(
            f"Found {len(mdir.all_dirs())} directories, {len(mdir.all_video_files())} videos, "
            f"{len(mdir.all_image_files())} images"
        )
        return mdir

    async def _scan_all(self, paths: Sequence[Path], ctx: JobContext) -> list[MediaDir]:
        return [await self._scan(path, ctx) for path in paths]

    async def _reindex_all(
        self, paths: Sequence[Path], ctx: JobContext, lo: float = 0, hi: float = 100, **options: typing.Any,
    ) -> Result:
        n = len(paths)
        return merge_rescans([
            await self._reindex(path, ctx, _span(lo, hi, i, n), _span(lo, hi, i + 1, n), **options)
            for i, path in enumerate(paths)
        ])

    async def _reindex(
        self,
        path: Path,
        ctx: JobContext,
        lo: float = 0,
        hi: float = 100,
        *,
        overwrite_subtitles: bool = False,
        subtitle_workers: int = 2,
    ) -> Result:
        '''Rescan `path` into the index: upsert every directory, drop stale ones, probe new videos and
        store the text subtitles embedded in new or changed ones.'''
        mdir = await self._scan(path, ctx)
        dirs, videos_coll = self.deps.index.dirs, self.deps.index.videos
        scan_id = f"{ctx.job_id}:{ctx.job.attempt_count}"
        directories_end = lo + (hi - lo) * 0.35
        probes_end = lo + (hi - lo) * 0.7

        all_dirs = mdir.all_dirs()
        n = len(all_dirs)
        errors: list[str] = []
        ctx.log(f"Indexing {n} directories")
        for i, md in enumerate(all_dirs, 1):
            rel = self._rel(md.path)
            try:
                doc = await asyncio.to_thread(MediaDirIndexDoc.from_media_dir_scan, md)
                await dirs.upsert_directory(doc, scan_id=scan_id)
                ctx.log(f"[{i}/{n}] {rel}: {len(doc.video_files)} videos, {len(doc.image_files)} images")
            except Exception as e:
                logger.warning("Could not index %s; keeping previous entry", md.path, exc_info=True)
                errors.append(f"{rel}: {type(e).__name__}: {e}")
                ctx.log(f"[{i}/{n}] {rel}: ERROR {type(e).__name__}: {e} (kept previous entry)")
                await dirs.touch(md.path, scan_id)
            await ctx.checkpoint(_span(lo, directories_end, i, n), f"Indexing directories {i}/{n}: {rel}")
        removed = await dirs.delete_stale(path, scan_id)
        if removed:
            ctx.log(f"Removed {removed} directories that no longer exist")
        await self._link_into_parent(path)
        await self.deps.tree.sync(path)

        all_videos = mdir.all_video_files()
        m = len(all_videos)
        new_videos, probe_errors = 0, 0
        video_hashes: dict[Path, str] = {}
        ctx.log(f"Checking {m} videos for new files")
        for i, vf in enumerate(all_videos, 1):
            rel = self._rel(vf.path)
            file_hash = await asyncio.to_thread(index_hash_func, vf.path)
            video_hashes[vf.path] = file_hash
            if not await videos_coll.check_exists(file_hash):
                try:
                    vdoc = await asyncio.to_thread(VideoIndexDoc.from_video_file_scan, vf, file_hash)
                    await videos_coll.insert(vdoc)
                    new_videos += 1
                    ctx.log(f"[{i}/{m}] new: {rel} ({vdoc.probe.duration_str()})")
                except (FFMPEGError, pydantic.ValidationError) as e:
                    probe_errors += 1
                    errors.append(f"{rel}: {type(e).__name__}")
                    ctx.log(f"[{i}/{m}] unreadable: {rel} ({type(e).__name__})")
                except pymongo.errors.DuplicateKeyError:
                    pass
            await ctx.checkpoint(_span(directories_end, probes_end, i, m), f"Probing videos {i}/{m}: {rel}")
        ctx.log(f"Videos: {new_videos} new, {m - new_videos - probe_errors} already indexed, {probe_errors} unreadable")

        result: Result = {
            "directories": n,
            "directories_removed": removed,
            "videos": m,
            "videos_new": new_videos,
            "errors": _capped(errors),
            "error_count": len(errors),
        }
        subtitle_result = await self._index_subtitles(
            all_videos,
            video_hashes,
            ctx,
            probes_end,
            hi,
            workers=subtitle_workers,
            overwrite=overwrite_subtitles,
        )
        result["subtitles"] = subtitle_result
        result["error_count"] = len(errors) + int(subtitle_result["error_count"])
        result["errors"] = _capped([*errors, *typing.cast(list[str], subtitle_result["errors"])])
        return result

    async def _index_subtitles(
        self,
        videos: list[VideoFile],
        video_hashes: dict[Path, str],
        ctx: JobContext,
        lo: float,
        hi: float,
        *,
        workers: int,
        overwrite: bool,
    ) -> Result:
        unique: dict[str, VideoFile] = {}
        for video in videos:
            if video.path in video_hashes:
                unique.setdefault(video_hashes[video.path], video)

        extracted = skipped_existing = skipped_unavailable = 0
        tracks_found = cues_found = without_tracks = 0
        errors: list[str] = []

        async def one(item: tuple[str, VideoFile]) -> None:
            nonlocal extracted, skipped_existing, skipped_unavailable
            nonlocal tracks_found, cues_found, without_tracks
            file_hash, video = item
            rel = self._rel(video.path)
            try:
                document = await self.deps.index.videos.find_by_hash(file_hash)
            except VideoFileNotFoundError:
                skipped_unavailable += 1
                ctx.log(f"subtitles: skipped {rel} (video not indexed)")
                return
            indexed_at = document.subtitles_indexed_at
            indexed_timestamp = (
                indexed_at.replace(tzinfo=datetime.UTC).timestamp()
                if indexed_at is not None and indexed_at.tzinfo is None
                else indexed_at.timestamp()
                if indexed_at is not None
                else None
            )
            source_modified = (
                indexed_timestamp is None
                or video.path.stat().st_mtime > indexed_timestamp
            )
            if not overwrite and document.subtitles_indexed and not source_modified:
                skipped_existing += 1
                ctx.log(f"subtitles: skipped {rel} (already extracted)")
                return
            try:
                tracks = await asyncio.to_thread(extract_subtitle_tracks, video.path)
                await self.deps.index.videos.set_subtitle_tracks(file_hash, tracks)
            except (FFMPEGError, OSError, ValueError) as error:
                errors.append(f"{rel}: {type(error).__name__}: {error}")
                ctx.log(
                    f"subtitles: failed {rel} ({type(error).__name__}: {error})"
                )
                return
            extracted += 1
            tracks_found += len(tracks)
            cues_found += sum(len(track.cues) for track in tracks)
            if not tracks:
                without_tracks += 1
            ctx.log(
                f"subtitles: {rel}: {len(tracks)} track(s), "
                f"{sum(len(track.cues) for track in tracks)} cue(s)"
            )

        items = list(unique.items())
        ctx.log(
            f"Extracting embedded subtitles from {len(items)} indexed video(s) "
            f"with {workers} parallel FFmpeg process(es)"
            + (" (re-extracting existing data)" if overwrite else "")
        )
        await _bounded(
            items,
            one,
            workers,
            ctx,
            lambda n: (
                _span(lo, hi, n, len(items)),
                f"Extracting subtitles {n}/{len(items)}",
            ),
        )
        ctx.log(
            f"Subtitles: {extracted} extracted, {skipped_existing} already indexed, "
            f"{skipped_unavailable} unavailable, "
            f"{tracks_found} tracks, {cues_found} cues, {len(errors)} failed"
        )
        return {
            "videos": len(items),
            "extracted": extracted,
            "skipped_existing": skipped_existing,
            "skipped_unavailable": skipped_unavailable,
            "tracks": tracks_found,
            "cues": cues_found,
            "without_tracks": without_tracks,
            "errors": _capped(errors),
            "error_count": len(errors),
        }

    async def _link_into_parent(self, path: Path) -> None:
        '''Make sure an indexed parent lists `path` among its subdirectories (e.g. a folder created by a move).'''
        if self.deps.libraries.is_root(path):
            return
        try:
            parent = await self.deps.index.dirs.find_by_path(path.parent)
        except MediaDirIndexNotFoundError:
            return
        if parent is not None and path.name not in parent.subpaths:
            parent.subpaths[path.name] = str(path)
            await self.deps.index.dirs.upsert_directory(parent)


    async def _outermost_unindexed(self, path: Path) -> Path:
        '''`path`, or its highest ancestor whose parent isn't indexed yet, so one rescan links new folders into the tree.'''
        top = path
        while not self.deps.libraries.is_root(top):
            try:
                parent = await self.deps.index.dirs.find_by_path(top.parent)
            except MediaDirIndexNotFoundError:
                parent = None
            if parent is not None:
                break
            top = top.parent
        return top

    async def _unlink_from_parent(self, path: Path) -> None:
        '''Drop `path` from an indexed parent's subdirectory list (after the folder was removed).'''
        try:
            parent = await self.deps.index.dirs.find_by_path(path.parent)
        except MediaDirIndexNotFoundError:
            return
        if parent is not None and parent.subpaths.pop(path.name, None) is not None:
            await self.deps.index.dirs.upsert_directory(parent)


class ReindexHandler(_Base):
    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, ReindexRequest)
        paths, warnings = (await self._gallery_targets(req.path), []) if req.in_gallery else self._targets(req.path, ctx)
        async with self._locked(ctx, paths, exclusive=True):
            result = await self._reindex_all(
                paths,
                ctx,
                overwrite_subtitles=req.overwrite_subtitles,
                subtitle_workers=req.subtitle_workers,
            )
        if warnings:
            result["warnings"] = _capped(warnings)
        await self.deps.records.set_result(job_id, result)
        return None


class ThumbnailsHandler(_Base):
    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, ThumbnailsRequest)
        paths, warnings = (await self._gallery_targets(req.path), []) if req.in_gallery else self._targets(req.path, ctx)
        async with self._locked(ctx, paths, exclusive=False):
            result = await self._run(req, paths, ctx)
        if warnings:
            result["warnings"] = _capped(warnings)
        await self.deps.records.set_result(job_id, result)
        return None

    async def _run(self, req: ThumbnailsRequest, paths: list[Path], ctx: JobContext) -> Result:
        if req.in_gallery:
            videos = [VideoFile.from_path(p, check_exists=False) for p in await self._gallery_videos(req.path)]
        else:
            videos = [vf for mdir in await self._scan_all(paths, ctx) for vf in mdir.all_video_files()]
        if missing := self.deps.settings.missing_thumb_folder():
            raise PermanentJobError(
                f"The thumbnail folder {missing} can't be found. Make it available again or choose another one in the settings.",
                code="thumbnails_unavailable",
            )
        settings = self.deps.settings.values  # one snapshot, so all thumbnails of a job are alike
        thumb_path, workers = settings.thumb_path, req.workers or settings.thumb_workers
        thumb_path.mkdir(parents=True, exist_ok=True)
        created, skipped = 0, 0
        errors: list[str] = []
        claimed: set[str] = set()
        ctx.log(f"Generating thumbnails {settings.thumb_width} px wide, {settings.thumb_duration:g} s long, "
                f"{settings.thumb_fps} fps with {workers} parallel ffmpeg processes"
                + (" (regenerating existing)" if req.overwrite else ""))

        async def one(vf: VideoFile) -> None:
            nonlocal created, skipped
            file_hash = await asyncio.to_thread(index_hash_func, vf.path)
            out = thumb_path / f"{file_hash}.gif"
            # Identical files share a hash (and thumbnail); only generate it once.
            if file_hash in claimed or (not req.overwrite and out.exists() and out.stat().st_size > 0):
                skipped += 1
                return
            claimed.add(file_hash)
            tmp = thumb_path / f".{file_hash}.{uuid.uuid4().hex[:8]}.tmp.gif"
            try:
                await asyncio.to_thread(
                    make_animated_thumb, vf.path, str(tmp),
                    fps=settings.thumb_fps, target_period=settings.thumb_duration, width=settings.thumb_width,
                    height=-1, overwrite=True,
                )
                os.replace(tmp, out)
                created += 1
                ctx.log(f"created: {self._rel(vf.path)}")
            except FFMPEGError as e:
                errors.append(f"{self._rel(vf.path)}: {type(e).__name__}")
                ctx.log(f"failed: {self._rel(vf.path)} ({type(e).__name__})")
            finally:
                tmp.unlink(missing_ok=True)

        await _bounded(videos, one, workers, ctx, lambda n: (_span(0, 100, n, len(videos)), f"Thumbnails {n}/{len(videos)}"))
        ctx.log(f"Thumbnails: {created} created, {skipped} already existed, {len(errors)} failed")
        return {
            "videos": len(videos), "created": created, "skipped_existing": skipped,
            "errors": _capped(errors), "error_count": len(errors),
        }


class CleanupHandler(_Base):
    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, CleanupRequest)
        paths, warnings = self._targets(req.path, ctx)
        async with self._locked(ctx, paths, exclusive=not req.dry_run):
            result = await self._run(req, paths, ctx)
        if warnings:
            result["warnings"] = _capped(warnings)
        await self.deps.records.set_result(job_id, result)
        return None

    async def _run(self, req: CleanupRequest, paths: list[Path], ctx: JobContext) -> Result:
        mdirs = await self._scan_all(paths, ctx)
        videos = [vf for mdir in mdirs for vf in mdir.all_video_files() if vf.path.exists()]
        empty: list[Path] = []
        unprobable: list[Path] = []
        duplicates: list[tuple[Path, Path]] = []
        ctx.log("Dry run: nothing will be deleted" if req.dry_run else "Matching files WILL be deleted")

        if req.delete_empty:
            empty = [vf.path for vf in videos if vf.path.stat().st_size == 0]
            for p in empty:
                ctx.log(f"empty: {self._rel(p)}")
        flagged = set(empty)

        if req.delete_unprobable:
            candidates = [vf for vf in videos if vf.path not in flagged]
            for i, vf in enumerate(candidates, 1):
                try:
                    await asyncio.to_thread(vf.probe)
                except FFMPEGError as e:
                    unprobable.append(vf.path)
                    ctx.log(f"unprobable: {self._rel(vf.path)} ({type(e).__name__})")
                await ctx.checkpoint(_span(0, 50, i, len(candidates)), f"Probing {i}/{len(candidates)}")
            flagged |= set(unprobable)

        if req.delete_duplicates:
            all_dirs = [md for mdir in mdirs for md in mdir.all_dirs()]
            for i, md in enumerate(all_dirs, 1):
                in_dir = [vf.path for vf in md.videos if vf.path.exists() and vf.path not in flagged]
                # Never delete the copy the gallery shows and keep one that was removed from it.
                shown, removed = await self.deps.tree.shown_and_removed(in_dir)
                found = await asyncio.to_thread(fileops.find_duplicates, in_dir, shown, removed)
                for dup, kept in found:
                    ctx.log(f"duplicate: {self._rel(dup)} (same as {kept.name})")
                duplicates += found
                await ctx.checkpoint(_span(50, 80, i, len(all_dirs)), f"Comparing files {i}/{len(all_dirs)} dirs")

        to_delete = empty + unprobable + [dup for dup, _ in duplicates]
        if not req.dry_run:
            for i, p in enumerate(to_delete, 1):
                p.unlink(missing_ok=True)
                ctx.log(f"deleted: {self._rel(p)}")
                await ctx.checkpoint(_span(80, 85, i, len(to_delete)), f"Deleting {i}/{len(to_delete)}")
        ctx.log(f"{'Would delete' if req.dry_run else 'Deleted'} {len(to_delete)} files "
                f"({len(empty)} empty, {len(unprobable)} unprobable, {len(duplicates)} duplicates)")

        result: Result = {
            "dry_run": req.dry_run,
            "deleted": 0 if req.dry_run else len(to_delete),
            "counts": {"empty": len(empty), "unprobable": len(unprobable), "duplicates": len(duplicates)},
            "empty": _capped(self._rel(p) for p in empty),
            "unprobable": _capped(self._rel(p) for p in unprobable),
            "duplicates": _capped(f"{self._rel(d)} (kept {k.name})" for d, k in duplicates),
        }
        if to_delete and not req.dry_run:
            result["reindex"] = await self._reindex_all(paths, ctx, 85, 100)
        return result


class ConvertMp4Handler(_Base):
    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, ConvertMp4Request)
        paths, warnings = self._targets(req.path, ctx)
        async with self._locked(ctx, paths, exclusive=True):
            result = await self._run(job_id, paths, ctx)
        if warnings:
            result["warnings"] = _capped(warnings)
        await self.deps.records.set_result(job_id, result)
        return None

    async def _run(self, job_id: str, paths: list[Path], ctx: JobContext) -> Result:
        sources = [vf.path for mdir in await self._scan_all(paths, ctx) for vf in mdir.all_video_files() if vf.path.suffix.lower() != ".mp4"]
        total = len(sources)
        converted, skipped = 0, 0
        errors: list[str] = []
        ctx.log(f"{total} non-MP4 videos")
        for i, src in enumerate(sources, 1):
            dst = src.with_suffix(".mp4")
            if dst.exists():
                skipped += 1
                ctx.log(f"[{i}/{total}] skipped (MP4 exists): {self._rel(src)}")
            else:
                ctx.log(f"[{i}/{total}] converting: {self._rel(src)}")
                await ctx.checkpoint(_span(0, 85, i - 1, total), f"Converting {i}/{total}: {self._rel(src)}", force=True)
                tmp = dst.with_name(f".{dst.stem}.{job_id[:8]}.tmp.mp4")
                try:
                    await asyncio.to_thread(ffmpeg(input=ffinput(src), output=ffoutput(tmp, y=True)).run)
                    os.replace(tmp, dst)
                    converted += 1
                except FFMPEGError as e:
                    errors.append(f"{self._rel(src)}: {type(e).__name__}")
                    ctx.log(f"[{i}/{total}] failed: {self._rel(src)} ({type(e).__name__})")
                finally:
                    tmp.unlink(missing_ok=True)
            await ctx.checkpoint(_span(0, 85, i, total), f"Converting {i}/{total}")

        result: Result = {
            "candidates": total, "converted": converted, "skipped_existing": skipped,
            "errors": _capped(errors), "error_count": len(errors),
        }
        if converted:
            result["reindex"] = await self._reindex_all(paths, ctx, 85, 100)
        return result


def _as_utc(value: datetime.datetime) -> datetime.datetime:
    return value.replace(tzinfo=datetime.UTC) if value.tzinfo is None else value.astimezone(datetime.UTC)


class MontageHandler(_Base):
    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, MontageRequest)
        sources = []
        for source in req.sources:
            try:
                sources.append(resolve_allowed_source(source, (*self.deps.libraries.roots, *self.deps.settings.copy_source_roots)))
            except PathOutsideRootError as e:
                raise PermanentJobError(str(e), code="invalid_source") from e
        output = self._target(req.output)
        if output.exists() and not req.overwrite:
            raise PermanentJobError(f"Output already exists: {req.output}", code="output_exists")
        async with self._locked(ctx, [output.parent], exclusive=True):
            result = await self._run(job_id, req, sources, output, ctx)
        await self.deps.records.set_result(job_id, result)
        return None

    async def _run(self, job_id: str, req: MontageRequest, sources: list[Path], output: Path, ctx: JobContext) -> Result:
        start = _as_utc(req.start) if req.start else None
        end = _as_utc(req.end) if req.end else None
        candidates: list[Path] = []
        for source in sources:
            if not source.is_dir():
                raise PermanentJobError(f"Source directory not found: {source}", code="not_found")
            ctx.log(f"Listing files in {source} ...")
            found = await asyncio.to_thread(
                lambda s=source: [
                    p for p in s.rglob("*")
                    if p.suffix.lower() in VIDEO_SUFFIXES and p.is_file()
                    and (req.name_contains is None or req.name_contains in p.name)
                ]
            )
            candidates.extend(found)
        candidates = sorted(set(candidates))
        total = len(candidates)
        selected: list[Path] = []
        undated, errors = 0, []
        if start is None and end is None:
            selected = candidates
            ctx.log(f"No date range given; using all {total} videos")
        else:
            ctx.log(f"Probing {total} videos for creation_time between {start.isoformat() if start else 'any'} and {end.isoformat() if end else 'any'}")
        for i, path in enumerate(candidates if (start or end) else [], 1):
            try:
                info = await asyncio.to_thread(probe, path)
                raw = (info.tags or {}).get("creation_time")
                if raw is None:
                    undated += 1
                    continue
                created = _as_utc(datetime.datetime.fromisoformat(str(raw)))
                if (start is None or start <= created) and (end is None or created <= end):
                    selected.append(path)
            except (FFMPEGError, ValueError, OverflowError) as e:
                errors.append(f"{self._display(path)}: {type(e).__name__}")
                ctx.log(f"unreadable: {self._display(path)} ({type(e).__name__})")
            await ctx.checkpoint(_span(0, 30, i, total), f"Probing videos {i}/{total}")
        if start or end:
            ctx.log(f"{len(selected)} of {total} videos are in the date range ({undated} without creation_time)")

        result: Result = {
            "output": req.output,
            "videos_found": total,
            "videos_selected": len(selected),
            "videos_without_creation_time": undated,
            "errors": _capped(errors),
            "error_count": len(errors),
        }
        if not selected:
            raise PermanentJobError("No videos matched.", code="no_videos")

        output.parent.mkdir(parents=True, exist_ok=True)
        tmp = output.with_name(f".{output.stem}.{job_id[:8]}.tmp.mp4")
        ctx.log(f"Creating montage {req.output} from {len(selected)} videos (this step cannot be canceled midway)")
        await ctx.checkpoint(30, "Rendering montage", force=True)
        try:
            await ctx.run_in_thread(
                create_montage,
                video_files=selected,
                output_filename=str(tmp),
                clip_ratio=req.clip_ratio,
                target_duration=req.target_duration,
                clip_duration=req.clip_duration,
                random_seed=req.random_seed,
                width=req.width,
                height=req.height,
                fps=req.fps,
                use_cuda=req.use_cuda,
                num_cores=req.workers,
                tmp_dir=output.parent,  # clips can be many GB; /tmp may be RAM-backed
                max_clips_per_video=req.max_clips_per_video,
                max_total_clips=req.max_total_clips,
                shuffle_clips=req.shuffle_clips,
                overwrite=True,
            )
            os.replace(tmp, output)
        except FFMPEGError as e:
            raise PermanentJobError(f"ffmpeg failed: {e}", code="ffmpeg_failed") from e
        finally:
            tmp.unlink(missing_ok=True)
        ctx.log("Montage created")
        result["reindex"] = await self._reindex(output.parent, ctx, 90, 100)
        return result


class CompilationHandler(_Base):
    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, CompilationRequest)
        sources = [self._target(source) for source in req.sources]
        output = self._target(req.output)
        # The sources are held too, so that no other job moves or deletes them halfway through.
        async with self._locked(ctx, [output.parent, *dict.fromkeys(sources)], exclusive=True):
            if output.exists() and not req.overwrite:
                raise PermanentJobError(f"Output already exists: {req.output}", code="output_exists")
            result = await self._run(job_id, req, sources, output, ctx)
        await self.deps.records.set_result(job_id, result)
        return None

    async def _run(self, job_id: str, req: CompilationRequest, sources: list[Path], output: Path, ctx: JobContext) -> Result:
        total = len(sources)
        clips = []
        for i, source in enumerate(sources, 1):
            try:
                clip = await asyncio.to_thread(probe_join_clip, source)
            except FFMPEGError as e:
                raise PermanentJobError(
                    f"Clip {i} can't be read, so nothing was compiled: {self._rel(source)}", code="unreadable_clip"
                ) from e
            clips.append(clip)
            ctx.log(f"[{i}/{total}] {self._rel(source)}: {clip.duration:.2f} s, {clip.width}x{clip.height}, "
                    f"{float(clip.fps):.2f} fps, {clip.video_codec}{'' if clip.has_audio else ', no audio'}")
            await ctx.checkpoint(_span(0, 5, i, total), f"Reading clips {i}/{total}")

        size = (req.width, req.height) if req.width and req.height else "largest" if req.resolution == "largest" else "first"
        plan = plan_join(clips, size, req.fps, req.allow_copy)
        warnings: list[str] = []
        if extra := sum(c.extra_tracks > 0 for c in clips):
            warnings.append(f"{extra} clip(s) have subtitles or additional audio tracks, which are not carried over.")

        output.parent.mkdir(parents=True, exist_ok=True)
        # Next to the output, since this can be many GB. Named after the job so that a retry clears an earlier attempt.
        tmp_dir = output.parent / f".{job_id[:8]}.compile.tmp"
        tmp = tmp_dir / "joined.mp4"
        copied = False
        try:
            await asyncio.to_thread(shutil.rmtree, tmp_dir, True)
            tmp_dir.mkdir()
            if plan.copy:
                ctx.log("All clips share one format: joining them without re-encoding")
                await ctx.checkpoint(5, "Joining clips", force=True)
                counts = [c.frames for c in clips]
                try:
                    await asyncio.to_thread(
                        join_segments, sources, tmp, tmp_dir / "list.txt",
                        with_audio=plan.with_audio, copy_audio=True, hevc=clips[0].video_codec == "hevc",
                    )
                    await asyncio.to_thread(
                        verify_join, tmp, duration=sum(c.duration for c in clips),
                        frames=None if None in counts else sum(n for n in counts if n is not None),
                        width=clips[0].width, height=clips[0].height, clips=total,
                    )
                    copied = True
                except FFMPEGError as e:
                    ctx.log(f"These clips can't be joined as they are, re-encoding instead ({type(e).__name__}: {e})")
            if not copied:
                if any(c.high_bit_depth for c in clips):
                    warnings.append("Some clips are 10-bit or HDR; the re-encoded compilation is 8-bit.")
                await self._encode(req, plan, clips, tmp_dir, tmp, warnings, ctx)
            os.replace(tmp, output)
        except FFMPEGError as e:
            code = "incomplete_join" if isinstance(e, JoinMismatchError) else "ffmpeg_failed"
            raise PermanentJobError(f"The clips could not be joined: {e}", code=code) from e
        finally:
            await asyncio.to_thread(shutil.rmtree, tmp_dir, True)
        for warning in warnings:
            ctx.log(f"Note: {warning}")

        made = await asyncio.to_thread(probe_join_clip, output)
        ctx.log(f"Created {req.output}: {total} clips, {made.duration:.2f} s, {made.width}x{made.height}")
        result: Result = {
            "output": self._rel(output),
            "clips": total,
            "duration": round(made.duration, 3),
            "width": made.width,
            "height": made.height,
            "fps": round(float(made.fps), 3),
            "reencoded": not copied,
            "warnings": _capped(warnings),
        }
        result["reindex"] = await self._reindex(output.parent, ctx, 92, 100)
        return result

    async def _encode(
        self, req: CompilationRequest, plan: JoinPlan, clips: list[JoinClip], tmp_dir: Path, tmp: Path,
        warnings: list[str], ctx: JobContext,
    ) -> None:
        total = len(clips)
        seconds = sum(c.duration for c in clips)
        ctx.log(f"Fitting clips to {plan.width}x{plan.height} at {float(plan.fps):.2f} fps")
        segments: list[Path] = []
        done = 0.0
        for i, clip in enumerate(clips, 1):
            name = self._rel(clip.path)
            await ctx.checkpoint(5 + int(80 * done / seconds), f"Encoding clip {i}/{total}: {name}", force=True)
            segment = tmp_dir / f"clip_{i:05}.mov"
            problems = await ctx.run_in_thread(
                encode_segment, clip, segment, plan, crf=req.crf, use_cuda=req.use_cuda
            )
            if problems:
                warnings.append(f"{name} may be damaged; ffmpeg reported: {problems.splitlines()[0][:300]}")
            segments.append(segment)
            done += clip.duration
            ctx.log(f"[{i}/{total}] encoded: {name}")
        await ctx.checkpoint(85, "Joining clips", force=True)
        await asyncio.to_thread(
            join_segments, segments, tmp, tmp_dir / "list.txt", with_audio=plan.with_audio, copy_audio=False,
        )
        frames = sum(segment_frames(c, plan) for c in clips)
        await asyncio.to_thread(
            verify_join, tmp, duration=float(frames / plan.fps), frames=frames,
            width=plan.width, height=plan.height, clips=total,
        )


class MoveIncompleteError(Exception):
    '''Some entries could not be moved, so the source folder still exists. Retried, as the cause may be transient.'''


class _MoveRunner(_Base):
    async def _run(self, job_id: str, workers: int, source: Path, dest: Path, ctx: JobContext) -> None:
        # Index entries live under the source's path as the library has it, which may be a link or its target.
        in_library = [p for p in dict.fromkeys((source, Path(os.path.realpath(source)))) if self.deps.libraries.find(p)]
        files: list[Path] = []
        others: list[Path] = []
        if source.is_dir():
            ctx.log(f"Listing files in {source} ...")
            await ctx.checkpoint(0, "Listing source files", force=True)
            if blocked := await asyncio.to_thread(fileops.unwritable_dirs, source):
                raise PermanentJobError(fileops.permission_message(source, blocked), code="permission_denied")
            files, others = await asyncio.to_thread(fileops.list_source_files, source)
        total_bytes = sum(f.stat().st_size for f in files) or 1
        ctx.log(f"Moving {len(files)} files ({total_bytes / 1e9:.2f} GB) and {len(others)} link(s) to {self._rel(dest)} "
                f"with {workers} parallel transfers")
        dest.mkdir(parents=True, exist_ok=True)
        tally = dict.fromkeys(fileops.MoveOutcome, 0)
        renamed: list[str] = []
        failed: list[str] = []
        processed_bytes = 0
        messages = {
            fileops.MoveOutcome.MOVED: "moved",
            fileops.MoveOutcome.DEDUPLICATED: "already present (same size), removed from source",
        }

        def note(rel: Path, moved: fileops.Moved, is_link: bool = False) -> None:
            if not is_link:
                tally[moved.outcome] += 1  # links are counted separately
            if moved.outcome is fileops.MoveOutcome.RENAMED:
                new = moved.path.relative_to(dest)
                renamed.append(f"{rel} -> {new}")
                ctx.log(f"RENAMED, something else is already at the destination: {rel} -> {new}")
            else:
                ctx.log(f"{'link ' if is_link else ''}{messages[moved.outcome]}: {rel}")

        async def one(src: Path) -> None:
            nonlocal processed_bytes
            size = src.stat().st_size
            rel = src.relative_to(source)
            try:
                moved = await asyncio.to_thread(fileops.move_file, src, dest / rel, job_id[:8], True)
            except OSError as e:
                failed.append(f"{rel}: {e.strerror or e}")
                ctx.log(f"ERROR, left in source: {rel} ({e.strerror or e})")
                return
            finally:
                processed_bytes += size
            note(rel, moved)

        await _bounded(files, one, workers, ctx, lambda n: (80 * processed_bytes / total_bytes, f"Moving files {n}/{len(files)}"))
        links_moved = 0
        for link in others:
            rel = link.relative_to(source)
            try:
                moved = await asyncio.to_thread(fileops.move_entry, link, dest / rel)
            except OSError as e:
                failed.append(f"{rel}: {e.strerror or e}")
                ctx.log(f"ERROR, left in source: {rel} ({e.strerror or e})")
                continue
            links_moved += 1
            note(rel, moved, is_link=True)

        await ctx.checkpoint(80, "Removing the source folder", force=True)
        remaining = await asyncio.to_thread(fileops.remove_source_tree, source)
        source_removed = not os.path.lexists(source)
        ctx.log("Source folder removed" if source_removed else f"Source folder NOT removed: {len(remaining)} item(s) left")
        ctx.log(f"Moved {tally[fileops.MoveOutcome.MOVED]}, {tally[fileops.MoveOutcome.DEDUPLICATED]} already present, "
                f"{len(renamed)} renamed, {len(failed)} errors")

        warnings: list[pydantic.JsonValue] = []
        if renamed:
            warnings.append(f"{len(renamed)} file(s) clashed with a different file at the destination and were kept under a numbered name.")
        if links_moved:
            warnings.append(f"{links_moved} symlink(s)/special file(s) were moved as they are; a relative link may now point elsewhere.")
        if failed:
            warnings.append(f"{len(failed)} entr(ies) could not be moved (see log).")
        result: Result = {
            "source": str(source),
            "dest": self._rel(dest),
            "files": len(files),
            "moved": tally[fileops.MoveOutcome.MOVED],
            "deduplicated": tally[fileops.MoveOutcome.DEDUPLICATED],
            "renamed": _capped(renamed),
            "links_moved": links_moved,
            "failed": _capped(failed),
            "source_removed": source_removed,
            "warnings": warnings,
        }
        await self.deps.records.set_result(job_id, result)

        dest_lo = 90 if in_library else 82
        shown = [p for d in in_library if (p := await self.deps.tree.folder_path_of_dir(d)) is not None]
        if in_library:
            ctx.log(f"Source is inside a library; updating the index for {self._rel(in_library[0])}")
            source_results = [await self._rescan_source(p, ctx, 82, dest_lo) for p in in_library]
            result["source_reindex"] = source_results[0]
            await self.deps.records.set_result(job_id, result)
        rescan = await self._outermost_unindexed(dest)
        ctx.log(f"Rescanning {self._rel(rescan)}")
        result["reindex"] = await self._reindex(rescan, ctx, dest_lo, 100)
        await self.deps.records.set_result(job_id, result)

        if source_removed:
            now = await self.deps.tree.folder_path_of_dir(dest)
            for path in shown:
                # Unless the user has placed it, the gallery folder has followed the one on disk.
                if now is None or path == now or await self.deps.tree.folder(path) is not None:
                    continue
                if stars := await self.deps.favorite_folders.move_prefix(path, now):
                    ctx.log(f"Moved {stars} folder favorite(s) to {now}")

        if not source_removed:
            first = "; ".join(failed[:3]) or ", ".join(str(p.relative_to(source)) for p in remaining[:3])
            raise MoveIncompleteError(
                f"The source folder still exists: {len(remaining)} item(s) could not be moved. {first}"
            )

    async def _rescan_source(self, source: Path, ctx: JobContext, lo: float, hi: float) -> Result:
        if source.is_dir():
            return await self._reindex(source, ctx, lo, hi)
        removed = await self.deps.index.dirs.delete_by_path_prefix(source)
        await self._unlink_from_parent(source)
        await self.deps.tree.sync(source)
        ctx.log(f"Source no longer exists; removed {removed} directories from the index")
        return {"directories": 0, "directories_removed": removed, "videos": 0, "videos_new": 0, "errors": [], "error_count": 0}


class MoveHandler(_MoveRunner):
    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, MoveRequest)
        try:
            source = resolve_allowed_source(req.source, self.deps.settings.copy_source_roots)
        except PathOutsideRootError as e:
            raise PermanentJobError(str(e), code="invalid_source") from e
        if fileops.is_protected_root(source, self.deps.settings.copy_source_roots):
            raise PermanentJobError(
                "A copy source root itself can't be moved, because the source folder is removed afterwards.",
                code="protected_source",
            )
        if problem := library_folder_problem(self.deps.libraries, source, "moved") or library_folder_problem(
            self.deps.libraries, source.resolve(), "moved"
        ):
            raise PermanentJobError(problem, code="protected_source")
        if not source.is_dir():
            if ctx.job.attempt_count <= 1:
                raise PermanentJobError(f"Source directory not found: {source}", code="not_found")
            ctx.log("The source folder is already gone (emptied by an earlier attempt)")
        dest = self._target(req.dest)
        # Lock the real locations too, so a symlink alias can't dodge another job's lock.
        async with self._locked(ctx, [source, source.resolve(), dest, dest.resolve()], exclusive=True):
            await self._run(job_id, req.workers, source, dest, ctx)
        return None


class MoveItemHandler(_MoveRunner):
    '''Moves one file or folder on disk to another folder in the libraries.'''

    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, MoveItemRequest)
        source, dest_dir = self._target(req.path), self._target(req.dest)
        if problem := library_folder_problem(self.deps.libraries, source, "moved"):
            raise PermanentJobError(problem, code="invalid_path")
        dest = dest_dir if req.merge_into_dest else dest_dir / (req.name or source.name)
        gone = not os.path.lexists(source)
        if gone:
            if ctx.job.attempt_count <= 1:
                raise PermanentJobError(f"Not found: {req.path}", code="not_found")
            ctx.log("The item is already gone (moved by an earlier attempt)")
        # A symlink is moved as a link; only real folders are merged file by file.
        is_folder = (not gone and source.is_dir() and not source.is_symlink()) or (gone and dest.is_dir())
        if req.merge_into_dest and not is_folder:
            raise PermanentJobError("Only a folder can be merged into another folder.", code="invalid_path")
        async with self._locked(ctx, [source, source.resolve(), dest_dir, dest_dir.resolve()], exclusive=True):
            if not dest_dir.is_dir():
                try:
                    dest_dir.mkdir(parents=True)
                except (FileExistsError, NotADirectoryError) as e:
                    raise PermanentJobError(f"Can't create {req.dest}: a file is in the way.", code="invalid_path") from e
                ctx.log(f"Created folder {req.dest}")
            if is_folder:
                await self._run(job_id, req.workers, source, dest, ctx)
            else:
                await self._run_single(job_id, source, dest, ctx)
        return None

    async def _run_single(self, job_id: str, source: Path, dest: Path, ctx: JobContext) -> None:
        result: Result = {"source": self._rel(source), "dest": self._rel(dest), "warnings": []}
        if os.path.lexists(source):
            ctx.log(f"Moving {self._rel(source)} to {self._rel(dest.parent)}")
            await ctx.checkpoint(0, "Moving file", force=True)
            try:
                if source.is_file() and not source.is_symlink():
                    moved = await asyncio.to_thread(fileops.move_file, source, dest, job_id[:8], True)
                else:
                    moved = await asyncio.to_thread(fileops.move_entry, source, dest)
            except OSError as e:
                raise MoveIncompleteError(f"Could not move {self._rel(source)}: {e.strerror or e}") from e
            result["dest"] = self._rel(moved.path)
            result["outcome"] = moved.outcome.value
            if moved.outcome is fileops.MoveOutcome.RENAMED:
                result["warnings"] = [f"Something else is already at the destination; kept as {moved.path.name}."]
            ctx.log(f"{moved.outcome.value}: {self._rel(source)} -> {self._rel(moved.path)}")
        await self.deps.records.set_result(job_id, result)

        # Rescan both sides; when one contains the other, the outer rescan covers it.
        parent, target = source.parent, await self._outermost_unindexed(dest.parent)
        if parent.is_relative_to(target):
            parent = target
        elif target.is_relative_to(parent):
            target = parent
        if parent != target:
            ctx.log(f"Rescanning {self._rel(parent)}")
            result["source_reindex"] = await self._reindex(parent, ctx, 10, 50)
            await self.deps.records.set_result(job_id, result)
        ctx.log(f"Rescanning {self._rel(target)}")
        result["reindex"] = await self._reindex(target, ctx, 50 if parent != target else 10, 100)
        await self.deps.records.set_result(job_id, result)


class DeleteItemHandler(_Base):
    '''Permanently deletes one file or folder on disk.'''

    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, DeleteItemRequest)
        source = self._target(req.path)
        if problem := library_folder_problem(self.deps.libraries, source, "deleted"):
            raise PermanentJobError(problem, code="invalid_path")
        if not os.path.lexists(source):
            if ctx.job.attempt_count <= 1:
                raise PermanentJobError(f"Not found: {req.path}", code="not_found")
            ctx.log("The item is already gone (deleted by an earlier attempt)")
        async with self._locked(ctx, [source], exclusive=True):
            result = await self._run(source, ctx)
        await self.deps.records.set_result(job_id, result)
        return None

    async def _run(self, source: Path, ctx: JobContext) -> Result:
        rel = self._rel(source)
        is_folder = source.is_dir() and not source.is_symlink()
        shown = await self.deps.tree.folder_path_of_dir(source)
        deleted = 0
        if is_folder:
            if blocked := await asyncio.to_thread(fileops.unwritable_dirs, source):
                raise PermanentJobError(
                    f"The server can't delete files in {len(blocked)} folder(s), e.g. {blocked[0]}. Nothing was deleted.",
                    code="permission_denied",
                )
            ctx.log(f"Listing files in {rel} ...")
            await ctx.checkpoint(0, "Listing files", force=True)
            files, others = await asyncio.to_thread(fileops.list_source_files, source)
            entries = [*files, *others]
            ctx.log(f"Deleting {len(entries)} files from {rel}")
            for i, path in enumerate(entries, 1):
                await asyncio.to_thread(path.unlink, missing_ok=True)
                deleted += 1
                await ctx.checkpoint(_span(0, 80, i, len(entries)), f"Deleting {i}/{len(entries)}")
            remaining = await asyncio.to_thread(fileops.remove_source_tree, source)
            if remaining:
                raise OSError(f"{len(remaining)} item(s) in {rel} could not be deleted, e.g. {remaining[0].name}")
        elif os.path.lexists(source):
            await ctx.checkpoint(0, "Deleting file", force=True)
            await asyncio.to_thread(source.unlink)
            deleted = 1
        ctx.log(f"Deleted {rel} ({deleted} file(s))")
        result: Result = {"path": rel, "deleted": deleted, "warnings": []}
        if is_folder:
            removed = await self.deps.index.dirs.delete_by_path_prefix(source)
            await self._unlink_from_parent(source)
            await self.deps.tree.sync(source)
            ctx.log(f"Removed {removed} directories from the index")
            result["directories_removed"] = removed
            if shown is not None and await self.deps.tree.folder(shown) is None:
                if dropped := await self.deps.favorite_folders.remove_prefix(shown):
                    ctx.log(f"Removed {dropped} folder favorite(s)")
        else:
            result["reindex"] = await self._reindex(source.parent, ctx, 80, 100)
        return result


def build_handlers(deps: MediaJobDeps) -> dict[str, JobHandler]:
    # Imported here because that module builds on this one.
    from .apply_layout import ApplyLayoutHandler
    from .optical_flow import OpticalFlowHandler
    from .transcribe import TranscribeHandler

    return {
        REINDEX: ReindexHandler(deps),
        THUMBNAILS: ThumbnailsHandler(deps),
        CLEANUP: CleanupHandler(deps),
        CONVERT_MP4: ConvertMp4Handler(deps),
        MOVE: MoveHandler(deps),
        MOVE_ITEM: MoveItemHandler(deps),
        DELETE_ITEM: DeleteItemHandler(deps),
        MONTAGE: MontageHandler(deps),
        COMPILATION: CompilationHandler(deps),
        OPTICAL_FLOW: OpticalFlowHandler(deps),
        TRANSCRIBE: TranscribeHandler(deps),
        APPLY_LAYOUT: ApplyLayoutHandler(deps),
    }
