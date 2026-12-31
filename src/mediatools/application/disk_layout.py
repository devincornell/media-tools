'''Works out how to make the files on disk match the gallery. Nothing here changes a file.'''
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import os
import typing
from collections.abc import Collection, Iterable
from pathlib import Path

from ..contracts import DiskDeletion, DiskMove, DiskPlan, DiskProblem
from ..index_db import GalleryEntry
from .errors import LibraryNotFoundError
from .gallery_tree import GalleryTree
from .libraries import Libraries

MAX_LISTED = 500


class PlannedMove(typing.NamedTuple):
    entry: GalleryEntry
    source: Path
    target: Path


class Problem(typing.NamedTuple):
    path: str
    reason: str


@dataclasses.dataclass(frozen=True)
class Layout:
    '''The changes on disk that would make it match the gallery.'''

    moves: list[PlannedMove]
    deletions: list[GalleryEntry]
    folders: dict[str, Path]  # every gallery folder and its place on disk
    problems: list[Problem]
    copy_bytes: int

    def new_folders(self) -> int:
        return sum(not folder.exists() for folder in self.folders.values())

    def fingerprint(self, library: str | None, delete_removed: bool) -> str:
        digest = hashlib.sha256(repr((library, delete_removed)).encode())
        for part in (
            sorted((str(m.source), str(m.target)) for m in self.moves),
            sorted((str(e.file), e.size) for e in self.deletions) if delete_removed else [],
            sorted(str(p) for p in self.folders.values() if not p.exists()),
        ):
            digest.update(repr(part).encode(errors="surrogateescape"))
        return digest.hexdigest()


class _Folders:
    '''Facts about folders on disk, each looked up once.'''

    def __init__(self, libraries: Libraries):
        self._libraries = libraries
        self._links: dict[Path, bool] = {}
        self._writable: dict[Path, bool] = {}

    def through_link(self, folder: Path) -> bool:
        '''Whether a folder in a library is really somewhere else.'''
        if folder not in self._links:
            library = self._libraries.find(folder)
            assert library is not None
            real = os.path.join(os.path.realpath(library.path), folder.relative_to(library.path))
            self._links[folder] = os.path.realpath(folder) != os.path.normpath(real)
        return self._links[folder]

    def writable(self, folder: Path) -> bool:
        if folder not in self._writable:
            self._writable[folder] = os.access(folder, os.W_OK | os.X_OK)
        return self._writable[folder]


def _existing(folder: Path) -> Path:
    return next(p for p in (folder, *folder.parents) if os.path.lexists(p))


def file_problem(libraries: Libraries, entry: GalleryEntry, folders: _Folders | None = None) -> str | None:
    '''Why the file of an entry must not be moved or deleted.'''
    folders = folders or _Folders(libraries)
    assert entry.file is not None
    path = Path(entry.file)
    library = libraries.find(path)
    if library is None or not library.path.is_dir():
        return "Its library is not available."
    if not os.path.lexists(path):
        return "The file is not on disk any more. Rescan its folder."
    if path.is_symlink() or folders.through_link(path.parent):
        # The same file may be shown somewhere else under its real path.
        return "It is reached through a symbolic link."
    if not path.is_file():
        return "It is not a regular file."
    if not folders.writable(path.parent):
        return f"The server can't write to {path.parent}."
    return None


def _shown_through_links(libraries: Libraries, entries: Iterable[GalleryEntry], folders: _Folders) -> dict[str, str]:
    '''Files that a visible entry only reaches through a symbolic link, which would break if they were moved or deleted,
    with that as the reason to leave them alone.'''
    links: dict[Path, set[str]] = {}

    def links_in(folder: Path) -> set[str]:
        if folder not in links:
            try:
                with os.scandir(folder) as found:
                    links[folder] = {f.name for f in found if f.is_symlink()}
            except OSError:
                links[folder] = set()
        return links[folder]

    linked: dict[str, str] = {}
    for entry in entries:
        if not entry.visible or entry.file is None:
            continue
        path = Path(entry.file)
        library = libraries.find(path)
        if library is None or not folders.through_link(path.parent) and path.name not in links_in(path.parent):
            continue
        real = Path(os.path.realpath(path))
        reason = f"The gallery also shows it as {entry.path}, through a symbolic link."
        linked[str(real)] = reason
        # Library folders can be links themselves, and entries are stored below the link.
        for other in libraries.items:
            home = Path(os.path.realpath(other.path))
            if real.is_relative_to(home):
                linked[str(other.path / real.relative_to(home))] = reason
    return linked


def changed_since_scan(entry: GalleryEntry) -> bool:
    '''Whether another file may have taken the place of the one the user knows.'''
    assert entry.file is not None
    now = os.stat(entry.file)
    return now.st_size != entry.size or abs(now.st_mtime - entry.mtime) > 0.01


def build_layout(
    libraries: Libraries, entries: Iterable[GalleryEntry], *, library: str | None = None, delete_removed: bool = False,
    deletion_job: str | None = None,
) -> Layout:
    '''Compare the gallery with the disk (blocking). With `library`, only that part of the gallery and of the disk; with
    `deletion_job`, only the deletions that were approved for that job.'''
    entries = sorted(entries, key=lambda e: e.path)
    known = _Folders(libraries)
    linked = _shown_through_links(libraries, entries, known)
    wanted: list[PlannedMove] = []
    deletions: list[GalleryEntry] = []
    removed: set[str] = set()
    folders: dict[str, Path] = {}
    problems: list[Problem] = []

    def target_of(entry: GalleryEntry) -> Path | None:
        name, _, rest = entry.path.partition("/")
        home = libraries.get(name)
        if home is None or library not in (None, name) or not home.path.is_dir():
            return None
        return home.path / rest

    for entry in entries:
        if entry.file is not None and entry.removed_at is not None and entry.missing_since is None:
            removed.add(entry.file)
            home = libraries.find(Path(entry.file))
            if home is None or library not in (None, home.name):
                continue
            if deletion_job is not None and entry.deletion_job != deletion_job:
                continue
            if problem := file_problem(libraries, entry, known) or linked.get(entry.file):
                problems += [Problem(libraries.rel(Path(entry.file)), problem)] if delete_removed else []
            elif changed_since_scan(entry):
                problems += [Problem(
                    libraries.rel(Path(entry.file)), "It was changed since the last scan, so it may be another file. Rescan its folder.",
                )] if delete_removed else []
            else:
                deletions.append(entry)
        elif entry.visible and entry.is_folder:
            if (place := target_of(entry)) is not None:
                folders[entry.path] = place
        elif entry.visible and entry.file is not None:
            name = entry.path.partition("/")[0]
            home = libraries.get(name)
            if home is None or library not in (None, name) or home.path / entry.path.partition("/")[2] == Path(entry.file):
                continue
            place = target_of(entry)
            if place is None:
                problems.append(Problem(entry.path, f"Library {name} is not available."))
            elif problem := file_problem(libraries, entry, known) or linked.get(entry.file):
                problems.append(Problem(entry.path, problem))
            else:
                wanted.append(PlannedMove(entry, Path(entry.file), place))

    moves = wanted
    leaving_anyway = {typing.cast(str, e.file) for e in deletions} if delete_removed else set()
    while True:
        # A file that can't move stays in the way of others, which may stop more of them.
        leaving = leaving_anyway | {str(m.source) for m in moves}
        possible = []
        for move in moves:
            if problem := _target_problem(move.target, leaving, removed, known):
                problems.append(Problem(move.entry.path, problem))
            else:
                possible.append(move)
        if len(possible) == len(moves):
            break
        moves = possible
    copy_bytes = sum(
        m.entry.size for m in moves if m.source.parent.stat().st_dev != _existing(m.target.parent).stat().st_dev
    )
    return Layout(moves=moves, deletions=deletions, folders=folders, problems=problems, copy_bytes=copy_bytes)


def _target_problem(target: Path, leaving: Collection[str], removed: Collection[str], known: _Folders) -> str | None:
    if os.path.lexists(target) and str(target) not in leaving:
        if str(target) in removed:
            return "A removed file still has this path on disk. Delete the removed files too, or rename this item."
        return "Something else has this path on disk."
    above = _existing(target.parent)
    if not above.is_dir():
        if str(above) in leaving:
            return None
        return f"{above} is a file, not a folder."
    if known.through_link(target.parent):
        return "Its folder on disk is a symbolic link."
    if not known.writable(above):
        return f"The server can't write to {above}."
    return None


@dataclasses.dataclass(frozen=True)
class DiskLayoutService:
    '''Previews what applying the gallery to the disk would do.'''

    libraries: Libraries
    tree: GalleryTree

    async def layout(
        self, library: str | None = None, delete_removed: bool = False, deletion_job: str | None = None,
    ) -> Layout:
        if library is not None and self.libraries.get(library) is None:
            raise LibraryNotFoundError(f"There is no library named {library!r}.")
        entries = await self.tree.store.everything()
        return await asyncio.to_thread(
            build_layout, self.libraries, entries, library=library, delete_removed=delete_removed, deletion_job=deletion_job,
        )

    async def plan(self, library: str | None = None, delete_removed: bool = False) -> DiskPlan:
        found = await self.layout(library, delete_removed)
        rel = self.libraries.rel

        def view() -> DiskPlan:
            return DiskPlan(
                library=library,
                moves=[DiskMove(source=rel(m.source), target=rel(m.target), size=m.entry.size) for m in found.moves[:MAX_LISTED]],
                move_count=len(found.moves),
                copy_bytes=found.copy_bytes,
                new_folders=found.new_folders(),
                deletions=[
                    DiskDeletion(path=rel(Path(typing.cast(str, e.file))), size=e.size) for e in found.deletions[:MAX_LISTED]
                ],
                deletion_count=len(found.deletions),
                deletion_bytes=sum(e.size for e in found.deletions),
                problems=[DiskProblem(path=p.path, reason=p.reason) for p in found.problems[:MAX_LISTED]],
                problem_count=len(found.problems),
                fingerprint=found.fingerprint(library, delete_removed),
            )

        return await asyncio.to_thread(view)
