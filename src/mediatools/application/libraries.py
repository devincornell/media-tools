from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import re
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Protocol

from ..contracts import (
    LibraryAdded,
    LibraryAddRequest,
    LibraryList,
    LibraryRemoved,
    LibraryView,
    ReindexRequest,
    ThumbnailsRequest,
)
from ..index_db import (
    JOB_PATH_FIELDS,
    DirectorySizeRow,
    LibraryExistsError,
    LibraryRecord,
    MediaJobRecord,
)
from ..jobs import Job, JobStatus
from .errors import (
    InvalidLibraryError,
    LibraryConflictError,
    LibraryNotFoundError,
    LibraryUnavailableError,
    PathOutsideRootError,
)
from .paths import is_unrestricted, resolve_allowed_source

logger = logging.getLogger(__name__)

MAX_NAME_LENGTH = 64
# Names appear in URLs and as the first path component, so only characters that need no escaping are allowed.
_NAME = re.compile(r"[\w(][\w .()-]*")
_JOB_PAGE = 200


class LibraryStore(Protocol):
    async def list_all(self) -> list[LibraryRecord]: ...
    async def insert(self, record: LibraryRecord) -> None: ...
    async def delete(self, name: str) -> bool: ...


class Libraries:
    '''The current libraries, and the mapping between disk paths and files.

    A disk path is `<library name>/<path inside the library's folder>`; `.` is the top level, which lists the libraries
    and is not a real folder. Libraries never overlap, so every file has exactly one disk path.

    Gallery paths look the same, but say where an item is in the gallery, which the user can rearrange without moving
    files. Only `GalleryTree` knows which file is at a gallery path: never pass one to `resolve`.
    '''

    def __init__(self, items: Iterable[LibraryRecord] = (), store: LibraryStore | None = None):
        self._items = {r.name: r for r in items}
        self._store = store

    @classmethod
    def of(cls, **paths: Path) -> Libraries:
        '''A fixed set of libraries, given as name=path.'''
        return cls(LibraryRecord(name=name, path_str=str(path)) for name, path in paths.items())

    async def refresh(self) -> None:
        '''Reload from the store, since another process may have added or removed a library.'''
        if self._store is not None:
            self._items = {r.name: r for r in await self._store.list_all()}

    @property
    def items(self) -> tuple[LibraryRecord, ...]:
        return tuple(self._items.values())

    @property
    def roots(self) -> tuple[Path, ...]:
        return tuple(r.path for r in self._items.values())

    def get(self, name: str) -> LibraryRecord | None:
        return self._items.get(name)

    @staticmethod
    def is_top(rel_path: str) -> bool:
        return os.path.normpath(rel_path or ".") == "."

    def gallery_path(self, path: str) -> str:
        '''A gallery path in its normal form, rejecting ones that aren't in a library. `.` is the top level.'''
        normalized = os.path.normpath(path or ".")
        name = normalized.partition("/")[0]
        if normalized != "." and self._items.get(name) is None:
            raise PathOutsideRootError(f"There is no library named {name!r} (paths start with a library name).")
        return normalized

    def resolve(self, rel_path: str) -> Path:
        '''The file or folder at a disk path, rejecting paths outside every library (lexically, so symlinks inside
        a library still work).'''
        normalized = os.path.normpath(rel_path or ".")
        if os.path.isabs(normalized):
            path = Path(normalized)
            if self.find(path) is None:
                raise PathOutsideRootError(f"Path is outside every library: {rel_path}")
            return path
        name, _, rest = normalized.partition("/")
        if name == ".":
            raise PathOutsideRootError("Choose a folder inside a library; the top level only lists the libraries.")
        if name == "..":
            raise PathOutsideRootError(f"Path is outside every library: {rel_path}")
        library = self._items.get(name)
        if library is None:
            raise PathOutsideRootError(f"There is no library named {name!r} (paths start with a library name).")
        return library.path / rest if rest else library.path

    def resolve_available(self, rel_path: str) -> Path:
        '''Like `resolve`, but for writing: fails if the library's folder is missing (e.g. an unplugged drive), where
        creating folders would otherwise put files on the wrong disk.'''
        path = self.resolve(rel_path)
        library = self.find(path)
        if library is not None and not library.path.is_dir():
            raise LibraryUnavailableError(f"Library {library.name!r} is not available: {library.path} can't be found.")
        return path

    def find(self, path: Path) -> LibraryRecord | None:
        '''The library containing `path` (or whose root it is).'''
        return next((r for r in self._items.values() if path.is_relative_to(r.path)), None)

    def rel(self, path: Path) -> str:
        '''The disk path of a file or folder inside a library.'''
        library = self.find(path)
        if library is None:
            raise PathOutsideRootError(f"Path is outside every library: {path}")
        return library.name if path == library.path else f"{library.name}/{path.relative_to(library.path)}"

    def is_root(self, path: Path) -> bool:
        return path in self.roots

    def held_by(self, source: Path) -> LibraryRecord | None:
        '''A library whose folder is `source` or beneath it, so that moving or deleting `source` would destroy it.

        `source` itself is not followed if it is a symlink, but links in its parents are.
        '''
        places = (source, source.parent.resolve() / source.name)
        return next((r for r in self._items.values() if any(r.path.is_relative_to(p) for p in places)), None)


def library_folder_problem(libraries: Libraries, source: Path, action: str) -> str | None:
    '''Why `source` can't be moved or deleted, if that would take a library's own folder with it.'''
    library = libraries.held_by(source)
    if library is None:
        return None
    return (
        f"The folder of library {library.name!r} ({library.path}) can't be {action}. "
        "To take the library out of the gallery and keep its files, remove it in Admin."
    )


def check_name(name: str) -> str:
    name = name.strip()
    if len(name) > MAX_NAME_LENGTH or not _NAME.fullmatch(name):
        raise InvalidLibraryError(
            f"Library names may contain letters, digits, spaces and _ - . ( ), must start with a letter, digit, "
            f"underscore or bracket, and have at most {MAX_NAME_LENGTH} characters."
        )
    return name


def suggest_name(path: Path, taken: Iterable[str]) -> str:
    '''A valid name based on the folder's own name that no other library uses.'''
    base = re.sub(r"[^\w .()-]+", "-", path.name).lstrip(" .)-").rstrip()[:MAX_NAME_LENGTH - 5].rstrip() or "Library"
    used = {t.casefold() for t in taken}
    name, n = base, 2
    while name.casefold() in used:
        name, n = f"{base}-{n}", n + 1
    return name


def overlap_problem(path: Path, existing: Iterable[LibraryRecord]) -> str | None:
    for other in existing:
        if path == other.path:
            return f"{path} is already the library {other.name!r}."
        if path.is_relative_to(other.path):
            return f"{path} is already part of the library {other.name!r} ({other.path})."
        if other.path.is_relative_to(path):
            return f"{path} contains the library {other.name!r} ({other.path}); libraries can't overlap."
    return None


class LibraryIndex(Protocol):
    async def directory_sizes(self, prefix: Path) -> list[DirectorySizeRow]: ...
    async def delete_by_path_prefix(self, prefix: Path) -> int: ...


class GalleryArrangement(Protocol):
    async def library_added(self, name: str) -> None: ...
    async def check_library_removal(self, name: str) -> None: ...
    async def library_removed(self, name: str, root: Path) -> None: ...


class ActiveJobs(Protocol):
    async def list(
        self, *, status: JobStatus | None = None, job_type: str | None = None, limit: int = 50, offset: int = 0,
    ) -> tuple[list[Job], int]: ...


class JobRecords(Protocol):
    async def get_many(self, job_ids: Iterable[str]) -> dict[str, MediaJobRecord]: ...


class JobSubmitter(Protocol):
    async def submit(self, request: ReindexRequest | ThumbnailsRequest) -> Job: ...


@dataclasses.dataclass(frozen=True)
class LibraryService:
    '''Adds and removes libraries. Only the index changes: files on disk are never touched.'''

    libraries: Libraries
    store: LibraryStore
    allowed_roots: tuple[Path, ...]
    dirs: LibraryIndex
    tree: GalleryArrangement
    jobs: ActiveJobs
    records: JobRecords
    media_jobs: JobSubmitter
    after_add: Callable[[], Awaitable[None]] | None = None
    _lock: asyncio.Lock = dataclasses.field(default_factory=asyncio.Lock, compare=False, repr=False)

    async def list(self) -> LibraryList:
        await self.libraries.refresh()
        items = [await self._view(r) for r in sorted(self.libraries.items, key=lambda r: r.name.casefold())]
        return LibraryList(items=items)

    async def add(self, request: LibraryAddRequest) -> LibraryAdded:
        async with self._lock:
            await self.libraries.refresh()
            existing = self.libraries.items
            path = await asyncio.to_thread(self._check_folder, request.path)
            if problem := overlap_problem(path, existing):
                raise LibraryConflictError(problem)
            names = [r.name for r in existing]
            name = check_name(request.name) if request.name is not None else suggest_name(path, names)
            if name.casefold() in {n.casefold() for n in names}:
                raise LibraryConflictError(f"There is already a library named {name!r}.")
            record = LibraryRecord(name=name, path_str=str(path))
            try:
                await self.store.insert(record)
            except LibraryExistsError as e:
                raise LibraryConflictError(f"There is already a library with this name or folder: {name}") from e
            await self.libraries.refresh()
            if self.after_add is not None:
                await self.after_add()
            await self.tree.library_added(name)
        logger.info("Added library %r at %s", name, path)
        job_ids = []
        if request.scan:
            job_ids.append((await self.media_jobs.submit(ReindexRequest(path=name))).id)
        if request.thumbnails:
            job_ids.append((await self.media_jobs.submit(ThumbnailsRequest(path=name))).id)
        return LibraryAdded(library=await self._view(record), job_ids=job_ids)

    async def remove(self, name: str) -> LibraryRemoved:
        '''Drop a library and its folders from the index.

        Probe data, subtitles, thumbnails, favorites, playlists and telemetry are kept: they are invisible (in playlists:
        unavailable) without the library and apply again if the folder is added back under the same name. So does the
        way its items were arranged in the gallery.
        '''
        async with self._lock:
            await self.libraries.refresh()
            record = self.libraries.get(name)
            if record is None:
                raise LibraryNotFoundError(f"There is no library named {name!r}.")
            await self._require_idle(record)
            await self.tree.check_library_removal(name)
            await self.store.delete(name)
            await self.libraries.refresh()
            try:
                # A job may have started since the first check. Jobs that start from here on fail: the library is gone.
                await self._require_idle(record)
            except LibraryConflictError:
                await self.store.insert(record)
                await self.libraries.refresh()
                raise
            removed = await self.dirs.delete_by_path_prefix(record.path)
            await self.tree.library_removed(name, record.path)
        logger.info("Removed library %r (%s) from the index", name, record.path)
        return LibraryRemoved(name=name, path=record.path_str, folders_removed=removed)

    def _check_folder(self, raw: str) -> Path:
        try:
            path = resolve_allowed_source(raw, self.allowed_roots)
        except PathOutsideRootError as e:
            if is_unrestricted(self.allowed_roots):
                raise InvalidLibraryError(f"Enter an absolute path: {raw}") from e
            allowed = ", ".join(str(p) for p in self.allowed_roots)
            raise InvalidLibraryError(
                f"{raw} is not an absolute path inside a folder this server may use ({allowed}). "
                "The limit is set with SITE_ALLOWED_ROOTS when the server starts."
            ) from e
        if not path.is_dir():
            raise InvalidLibraryError(f"Folder not found: {raw}")
        if not os.access(path, os.R_OK | os.X_OK):
            raise InvalidLibraryError(f"The server can't read {raw}.")
        return path.resolve()

    async def _require_idle(self, record: LibraryRecord) -> None:
        '''Refuse while a job uses the library, since it would write the removed folders back into the index.'''
        for status in (JobStatus.RUNNING, JobStatus.QUEUED):
            offset = 0
            while True:
                jobs, total = await self.jobs.list(status=status, limit=_JOB_PAGE, offset=offset)
                records = await self.records.get_many(j.id for j in jobs)
                for job in jobs:
                    if (job_record := records.get(job.id)) and _uses(job_record, record):
                        raise LibraryConflictError(
                            f"Job {job.id[:8]} ({status.value}) is using {record.name!r}. Wait for it to finish or cancel it first."
                        )
                offset += _JOB_PAGE
                if offset >= total:
                    break

    async def _view(self, record: LibraryRecord) -> LibraryView:
        rows = await self.dirs.directory_sizes(record.path)
        return LibraryView(
            name=record.name,
            path=record.path_str,
            available=await asyncio.to_thread(lambda: record.path.is_dir() and os.access(record.path, os.R_OK | os.X_OK)),
            created_at=record.created_at,
            folders=len(rows),
            videos=sum(r.num_videos for r in rows),
            images=sum(r.num_images for r in rows),
            size=sum(r.bytes for r in rows),
        )


def _uses(job: MediaJobRecord, library: LibraryRecord) -> bool:
    '''Whether any path among a job's parameters is in `library`, or is the top level (every library).'''
    def inside(value: object, relative: bool) -> bool:
        if isinstance(value, str):
            if os.path.isabs(value):
                return Path(value).is_relative_to(library.path)
            return relative and os.path.normpath(value).partition("/")[0] in (library.name, ".")
        if isinstance(value, dict):
            return any(inside(v, relative) for v in value.values())
        if isinstance(value, list):
            return any(inside(v, relative) for v in value)
        return False

    if job.params.get("in_gallery"):
        return True  # the gallery can show files of any library in any folder
    return inside(job.target_path, True) or any(inside(v, k in JOB_PATH_FIELDS) for k, v in job.params.items())
