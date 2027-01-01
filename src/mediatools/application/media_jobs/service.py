from __future__ import annotations

import asyncio
import dataclasses
import os
from pathlib import Path

from ...contracts import (
    ApplyLayoutRequest,
    CleanupRequest,
    CompilationRequest,
    ConvertMp4Request,
    DeleteItemRequest,
    JobAttemptView,
    JobView,
    MediaJobPage,
    MediaJobView,
    MontageRequest,
    MoveItemRequest,
    MoveRequest,
    OpticalFlowRequest,
    ReindexRequest,
    ThumbnailsRequest,
    TranscribeRequest,
)
from ...index_db import MediaJobCollection, MediaJobRecord
from ...jobs import Job, JobManager, JobStatus, new_job_id
from ..disk_layout import DiskLayoutService
from ..errors import (
    GalleryConflictError,
    InvalidJobRequestError,
    MediaFileNotFoundError,
    PathOutsideRootError,
)
from ..gallery_tree import GalleryTree
from ..libraries import Libraries, library_folder_problem
from ..paths import resolve_allowed_source, resolve_flow_cache_dir
from ..site_settings import LiveSettings
from . import fileops
from .types import (
    APPLY_LAYOUT,
    CLEANUP,
    COMPILATION,
    CONVERT_MP4,
    DELETE_ITEM,
    KIND_BY_TYPE,
    MONTAGE,
    MOVE,
    MOVE_ITEM,
    OPTICAL_FLOW,
    PROJECT_RENDER,
    REINDEX,
    THUMBNAILS,
    TRANSCRIBE,
    TYPE_BY_KIND,
)

MediaJobRequest = (
    ReindexRequest
    | ThumbnailsRequest
    | CleanupRequest
    | ConvertMp4Request
    | MoveRequest
    | MoveItemRequest
    | DeleteItemRequest
    | MontageRequest
    | CompilationRequest
    | OpticalFlowRequest
    | TranscribeRequest
    | ApplyLayoutRequest
)

_TYPE_BY_REQUEST: dict[type, str] = {
    ReindexRequest: REINDEX,
    ThumbnailsRequest: THUMBNAILS,
    CleanupRequest: CLEANUP,
    ConvertMp4Request: CONVERT_MP4,
    MoveRequest: MOVE,
    MoveItemRequest: MOVE_ITEM,
    DeleteItemRequest: DELETE_ITEM,
    MontageRequest: MONTAGE,
    CompilationRequest: COMPILATION,
    OpticalFlowRequest: OPTICAL_FLOW,
    TranscribeRequest: TRANSCRIBE,
    ApplyLayoutRequest: APPLY_LAYOUT,
}


def to_job_view(job: Job) -> JobView:
    return JobView(
        id=job.id,
        job_type=job.job_type,
        status=job.status.value,
        progress_percent=job.progress_percent,
        progress_stage=job.progress_stage,
        request_ref=job.request_ref,
        result_ref=job.result_ref,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        cancel_requested=job.cancel_requested_at is not None,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        error_code=job.error_code,
        error_message=job.error_message,
    )


@dataclasses.dataclass(frozen=True)
class MediaJobService:
    '''Validates and submits media jobs, and presents them together with their parameters and results.'''

    libraries: Libraries
    settings: LiveSettings
    jobs: JobManager
    records: MediaJobCollection
    tree: GalleryTree
    max_attempts: int = 3

    async def submit(self, request: MediaJobRequest) -> Job:
        job_type = _TYPE_BY_REQUEST[type(request)]
        job_id = new_job_id()
        if isinstance(request, ApplyLayoutRequest):
            await self._confirm_layout(request, job_id)
            target = request.library or "."
        elif isinstance(request, ReindexRequest | ThumbnailsRequest | TranscribeRequest) and request.in_gallery:
            target = await self._gallery_folder(request)
        else:
            folder = self._validate(request)
            target = "." if folder is None else self.libraries.rel(folder)
        # Record first: the job only becomes claimable once its parameters exist.
        await self.records.insert(MediaJobRecord(
            job_id=job_id,
            job_type=job_type,
            target_path=target,
            params=request.model_dump(mode="json"),
        ))
        return await self.jobs.submit(job_type, job_id=job_id, max_attempts=self.max_attempts)

    async def get(self, job_id: str) -> MediaJobView:
        job = await self.jobs.get(job_id)
        return self._view(job, await self.records.get(job_id))

    async def cancel(self, job_id: str) -> MediaJobView:
        job = await self.jobs.cancel(job_id)
        return self._view(job, await self.records.get(job_id))

    async def list(
        self, *, status: JobStatus | None = None, kind: str | None = None, limit: int = 50, offset: int = 0
    ) -> MediaJobPage:
        job_type = TYPE_BY_KIND.get(kind) if kind else None
        if kind and job_type is None:
            raise InvalidJobRequestError(f"Unknown job kind: {kind}")
        jobs, total = await self.jobs.list(status=status, job_type=job_type, limit=limit, offset=offset)
        records = await self.records.get_many(j.id for j in jobs)
        return MediaJobPage(
            items=[self._listed(j, records.get(j.id)) for j in jobs], total=total, limit=limit, offset=offset
        )

    def _listed(self, job: Job, record: MediaJobRecord | None) -> MediaJobView:
        '''Without the contents of a video project, which would make the list, that pages poll, very large.'''
        view = self._view(job, record)
        if job.job_type != PROJECT_RENDER:
            return view
        return view.model_copy(update={"params": {k: v for k, v in view.params.items() if k != "plan"}})

    async def _confirm_layout(self, request: ApplyLayoutRequest, job_id: str) -> None:
        '''Accept only exactly what the user has reviewed, and mark the files that the job may delete.'''
        layout = await DiskLayoutService(self.libraries, self.tree).layout(request.library, request.delete_removed)
        if request.fingerprint != await asyncio.to_thread(layout.fingerprint, request.library, request.delete_removed):
            raise GalleryConflictError("The gallery or the files have changed since this was reviewed. Check the changes again.")
        if request.delete_removed and request.confirm_deletions != len(layout.deletions):
            raise InvalidJobRequestError(f"{len(layout.deletions)} file(s) would be deleted, not {request.confirm_deletions}.")
        if not layout.moves and not request.delete_removed and not await asyncio.to_thread(layout.new_folders):
            raise InvalidJobRequestError("There is nothing to do: the files on disk already match the gallery.")
        if request.delete_removed:
            await self.tree.approve_deletions([e.id for e in layout.deletions], job_id)

    async def _gallery_folder(self, request: ReindexRequest | ThumbnailsRequest | TranscribeRequest) -> str:
        raw = request.directory if isinstance(request, TranscribeRequest) else request.path
        try:
            path = self.libraries.gallery_path(raw or ".")
            if not await self.tree.disk_folders(path):
                raise InvalidJobRequestError(f"Nothing in {path} is on disk yet.")
        except (PathOutsideRootError, MediaFileNotFoundError) as e:
            raise InvalidJobRequestError(str(e)) from e
        return path

    def _validate(self, request: MediaJobRequest) -> Path | None:
        '''Check paths up front so bad requests fail fast; returns the target directory, or None for every library.'''
        if isinstance(request, MoveRequest):
            return self._validate_move(request)
        if isinstance(request, MoveItemRequest):
            return self._validate_move_item(request)
        if isinstance(request, DeleteItemRequest):
            return self._validate_delete_item(request)
        if isinstance(request, MontageRequest):
            return self._validate_montage(request)
        if isinstance(request, CompilationRequest):
            return self._validate_compilation(request)
        if isinstance(request, OpticalFlowRequest):
            return self._validate_optical_flow(request)
        if isinstance(request, TranscribeRequest):
            return self._validate_transcribe(request)
        assert not isinstance(request, ApplyLayoutRequest)
        if self.libraries.is_top(request.path):
            if not self.libraries.items:
                raise InvalidJobRequestError("There are no libraries yet.")
            return None
        target = self._in_library(request.path)
        if not target.is_dir():
            raise InvalidJobRequestError(f"Directory not found: {request.path}")
        return target

    def _validate_transcribe(self, request: TranscribeRequest) -> Path:
        source_name = request.video or request.directory
        assert source_name is not None
        try:
            source = resolve_allowed_source(source_name, self.libraries.roots)
        except PathOutsideRootError as e:
            raise InvalidJobRequestError(
                f"Only videos inside a library can be transcribed: {source_name}"
            ) from e
        if request.video is not None and not source.is_file():
            raise InvalidJobRequestError(f"Video not found: {request.video}")
        if request.directory is not None and not source.is_dir():
            raise InvalidJobRequestError(f"Directory not found: {request.directory}")
        writable_parent = source.parent if request.video is not None else source
        if request.embed and not os.access(writable_parent, os.W_OK | os.X_OK):
            raise InvalidJobRequestError(
                f"The server can't update videos in {self.libraries.rel(writable_parent)}."
            )
        return source.parent if request.video is not None else source

    def _validate_optical_flow(self, request: OpticalFlowRequest) -> Path | None:
        try:
            video = resolve_allowed_source(request.video, (*self.libraries.roots, *self.settings.copy_source_roots))
        except PathOutsideRootError as e:
            raise InvalidJobRequestError(str(e)) from e
        if not video.is_file():
            raise InvalidJobRequestError(f"Video not found: {request.video}")
        if request.cache_dir is not None:
            try:
                cache_dir = resolve_flow_cache_dir(
                    request.cache_dir, self.settings.flow_cache_path, (*self.libraries.roots, *self.settings.copy_source_roots)
                )
            except PathOutsideRootError as e:
                raise InvalidJobRequestError(str(e)) from e
            if cache_dir.exists() and not cache_dir.is_dir():
                raise InvalidJobRequestError(f"Cache directory is not a folder: {request.cache_dir}")
        requested = (
            (request.overlay_output, request.overlay_overwrite),
            (request.particles_output, request.particles_overwrite),
        )
        outputs: list[Path] = []
        for relative, overwrite in requested:
            if relative is None:
                continue
            output = self._in_library(relative)
            if output.exists() and not (overwrite or request.overwrite):
                raise InvalidJobRequestError(f"Output already exists: {relative}")
            outputs.append(output)
        # The job is listed under its first output's folder; with no output it only fills the flow cache.
        return outputs[0].parent if outputs else None

    def _validate_montage(self, request: MontageRequest) -> Path:
        for source in request.sources:
            try:
                path = resolve_allowed_source(source, (*self.libraries.roots, *self.settings.copy_source_roots))
            except PathOutsideRootError as e:
                raise InvalidJobRequestError(str(e)) from e
            if not path.is_dir():
                raise InvalidJobRequestError(f"Source directory not found: {source}")
        output = self._in_library(request.output)
        if output.exists() and not request.overwrite:
            raise InvalidJobRequestError(f"Output already exists: {request.output}")
        return output

    def _validate_compilation(self, request: CompilationRequest) -> Path:
        output = self._in_library(request.output)
        for source in dict.fromkeys(request.sources):
            path = self._in_library(source)
            if not path.is_file():
                raise InvalidJobRequestError(f"Video not found: {source}")
            if path.resolve() == output.resolve():
                raise InvalidJobRequestError(f"The output can't replace one of the videos being compiled: {source}")
        if output.is_dir():
            raise InvalidJobRequestError(f"Output is a folder: {request.output}")
        if output.exists() and not request.overwrite:
            raise InvalidJobRequestError(f"Output already exists: {request.output}")
        existing = next(p for p in output.parents if os.path.lexists(p))
        if not existing.is_dir():
            raise InvalidJobRequestError(f"Can't create {request.output}: {self.libraries.rel(existing)} is a file, not a folder.")
        if not os.access(existing, os.W_OK | os.X_OK):
            raise InvalidJobRequestError(f"The server can't write to {self.libraries.rel(existing)}.")
        return output

    def _validate_move(self, request: MoveRequest) -> Path:
        if not self.settings.copy_source_roots:
            raise InvalidJobRequestError("Move jobs are disabled: no folders to move from are set in the settings.")
        try:
            source = resolve_allowed_source(request.source, self.settings.copy_source_roots)
        except PathOutsideRootError as e:
            raise InvalidJobRequestError(str(e)) from e
        if not source.is_dir():
            raise InvalidJobRequestError(f"Source directory not found: {request.source}")
        if fileops.is_protected_root(source, self.settings.copy_source_roots):
            raise InvalidJobRequestError(
                "Choose a folder inside the copy source root, not the root itself: the source folder is removed after the move."
            )
        # The folder behind a symlinked source is removed too.
        if problem := library_folder_problem(self.libraries, source, "moved") or library_folder_problem(
            self.libraries, source.resolve(), "moved"
        ):
            raise InvalidJobRequestError(problem)
        if not os.access(source, os.W_OK | os.X_OK):
            raise InvalidJobRequestError(fileops.permission_message(source, [source]))
        dest = self._in_library(request.dest)
        dest_real, source_real = dest.resolve(), source.resolve()
        if dest_real.is_relative_to(source_real) or source_real.is_relative_to(dest_real):
            raise InvalidJobRequestError("Source and destination must not contain each other.")
        existing = next(p for p in (dest, *dest.parents) if p.exists())
        if not os.access(existing, os.W_OK | os.X_OK):
            raise InvalidJobRequestError(
                f"The server can't write to {existing} (owned by {fileops.user_name(existing.stat().st_uid)})."
            )
        return dest

    def _validate_move_item(self, request: MoveItemRequest) -> Path:
        source = self._in_library(request.path)
        if problem := library_folder_problem(self.libraries, source, "moved"):
            raise InvalidJobRequestError(problem)
        if not os.path.lexists(source):
            raise InvalidJobRequestError(f"Not found: {request.path}")
        dest = self._in_library(request.dest)
        # Missing destination folders are created by the job; the nearest existing one must be a writable folder.
        existing = next(p for p in (dest, *dest.parents) if os.path.lexists(p))
        if not existing.is_dir():
            raise InvalidJobRequestError(
                f"Can't create {request.dest}: {self.libraries.rel(existing)} is a file, not a folder."
            )
        name = request.name or source.name
        is_folder = source.is_dir() and not source.is_symlink()
        if request.merge_into_dest and not is_folder:
            raise InvalidJobRequestError("Only a folder can be merged into another folder.")
        if dest.resolve() == source.parent.resolve() and name == source.name and not request.merge_into_dest:
            raise InvalidJobRequestError("The item is already there.")
        target = dest if request.merge_into_dest else dest / name
        if is_folder:
            src_real, target_real = source.resolve(), target.resolve()
            if target_real.is_relative_to(src_real):
                raise InvalidJobRequestError("A folder can't be moved into itself.")
            # Merging into an ancestor: source/a/b.mp4 lands on target/a/b.mp4, which must not be inside the source.
            if src_real.is_relative_to(target_real) and os.path.lexists(source.joinpath(*src_real.relative_to(target_real).parts)):
                raise InvalidJobRequestError(
                    f"Can't merge into {self.libraries.rel(target)}: {source.name} contains an entry that would land inside itself."
                )
            if os.path.lexists(target) and not target.is_dir():
                raise InvalidJobRequestError(f"A file named {name} already exists in the destination folder.")
        elif target.is_dir() and not target.is_symlink():
            raise InvalidJobRequestError(f"A folder named {name} already exists in the destination folder.")
        for folder in (source.parent, existing):
            if not os.access(folder, os.W_OK | os.X_OK):
                raise InvalidJobRequestError(
                    f"The server can't write to {folder} (owned by {fileops.user_name(folder.stat().st_uid)})."
                )
        return dest

    def _validate_delete_item(self, request: DeleteItemRequest) -> Path:
        source = self._in_library(request.path)
        if problem := library_folder_problem(self.libraries, source, "deleted"):
            raise InvalidJobRequestError(problem)
        if not os.path.lexists(source):
            raise InvalidJobRequestError(f"Not found: {request.path}")
        if not os.access(source.parent, os.W_OK | os.X_OK):
            raise InvalidJobRequestError(
                f"The server can't delete from {source.parent} (owned by {fileops.user_name(source.parent.stat().st_uid)})."
            )
        return source

    def _in_library(self, rel: str) -> Path:
        try:
            return self.libraries.resolve_available(rel)
        except PathOutsideRootError as e:
            raise InvalidJobRequestError(str(e)) from e

    @staticmethod
    def _view(job: Job, record: MediaJobRecord | None) -> MediaJobView:
        return MediaJobView(
            job=to_job_view(job),
            kind=KIND_BY_TYPE.get(job.job_type, job.job_type),
            target=record.target_path if record else None,
            params=record.params if record else {},
            result=record.result if record else None,
            attempts=[
                JobAttemptView(
                    attempt_no=a.attempt_no,
                    status=a.status.value,
                    started_at=a.started_at,
                    finished_at=a.finished_at,
                    error_code=a.error_code,
                    error_message=a.error_message,
                )
                for a in job.attempts
            ],
        )
