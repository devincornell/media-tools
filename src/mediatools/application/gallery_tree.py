'''The gallery's own folder structure, which the user can rearrange without touching any file.'''
from __future__ import annotations

import asyncio
import collections
import dataclasses
import datetime
import os
import typing
import uuid
from collections.abc import Callable, Collection, Iterable, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path

from ..index_db import EntryKind, GalleryEntry, MediaDirIndexDoc
from .errors import (
    GalleryConflictError,
    InvalidGalleryChangeError,
    LibraryConflictError,
    MediaFileNotFoundError,
    PathOutsideRootError,
)
from .libraries import Libraries

MAX_NAME_BYTES = 255
MAX_PATH_BYTES = 3500
KEEP_MISSING = datetime.timedelta(days=30)


class TreeStore(typing.Protocol):
    def lock(self) -> AbstractAsyncContextManager[None]: ...
    async def get(self, entry_id: str) -> GalleryEntry | None: ...
    async def at(self, paths: Collection[str]) -> dict[str, GalleryEntry]: ...
    async def children(self, path: str) -> list[GalleryEntry]: ...
    async def beneath(self, path: str, kinds: Sequence[EntryKind] | None = None) -> list[GalleryEntry]: ...
    async def videos_by_hash(self, hashes: Collection[str]) -> list[GalleryEntry]: ...
    async def by_hash(self, hashes: Collection[str]) -> list[GalleryEntry]: ...
    async def by_file(self, files: Collection[str]) -> list[GalleryEntry]: ...
    async def by_dir(self, dirs: Collection[str]) -> list[GalleryEntry]: ...
    async def on_disk(self, root: Path) -> list[GalleryEntry]: ...
    async def hidden_at(self, paths: Collection[str]) -> list[GalleryEntry]: ...
    async def missing(self) -> list[GalleryEntry]: ...
    async def removed(self, removals: Collection[str] | None = None) -> list[GalleryEntry]: ...
    async def in_place(self, path: str) -> list[GalleryEntry]: ...
    async def everything(self) -> list[GalleryEntry]: ...
    async def write(self, entries: Iterable[GalleryEntry]) -> None: ...
    async def delete(self, ids: Collection[str]) -> int: ...
    async def move_subtree(self, old: str, new: str) -> None: ...
    async def hide(self, path: str, removed_at: datetime.datetime, removal: str) -> None: ...
    async def approve_deletion(self, ids: Collection[str], job_id: str) -> None: ...


class ScannedFolders(typing.Protocol):
    async def find_by_path_prefix(self, prefix: Path) -> list[MediaDirIndexDoc]: ...


class FolderFavorites(typing.Protocol):
    async def move_prefix(self, old: str, new: str) -> int: ...


class Relocated(typing.NamedTuple):
    old: str
    new: str
    wanted: str  # differs from `new` if that name was taken


@dataclasses.dataclass(frozen=True)
class Removal:
    '''Something the user removed from the gallery whose files are still on disk.'''

    id: str
    path: str
    kind: EntryKind
    files: int
    size: int
    removed_at: datetime.datetime


def check_item_name(name: str) -> str:
    '''Gallery names must be possible file names, so that the gallery's structure can be applied to the disk.'''
    if name in ("", ".", "..") or "/" in name or any(ord(c) < 32 or c == "\x7f" for c in name):
        raise InvalidGalleryChangeError(f"{name!r} can't be used as a file or folder name.")
    try:
        length = len(name.encode())
    except UnicodeEncodeError:
        raise InvalidGalleryChangeError("The name has characters that can't be stored.") from None
    if length > MAX_NAME_BYTES:
        raise InvalidGalleryChangeError(f"The name is too long: {name[:40]}\u2026")
    return name


def numbered(name: str, n: int, folder: bool = False) -> str:
    stem, dot, suffix = name.rpartition(".")
    return f"{stem} ({n}).{suffix}" if stem and dot and not folder else f"{name} ({n})"


def _common_ending(a: str, b: str) -> int:
    '''How many path components two paths have in common, counted from the end.'''
    count = 0
    for x, y in zip(reversed(a.split("/")), reversed(b.split("/"))):
        if x != y:
            break
        count += 1
    return count


def _join(parent: str, name: str) -> str:
    return f"{parent}/{name}" if parent else name


def _beneath(path: str, folder: str) -> bool:
    return path.startswith(f"{folder}/")


def _now() -> datetime.datetime:
    now = datetime.datetime.now(datetime.UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)  # as MongoDB stores it


class _Draft:
    '''Changes to the tree, worked out in memory and then written at once. Only used while holding the lock.'''

    def __init__(self, store: TreeStore, libraries: Libraries):
        self.store = store
        self.libraries = libraries
        self._forget()

    def _forget(self) -> None:
        self._known: dict[str, GalleryEntry] = {}
        self._children: dict[str, dict[str, GalleryEntry]] = {}
        self._by_dir: dict[str, GalleryEntry | None] = {}
        self._dirty: dict[str, GalleryEntry] = {}

    async def save(self) -> None:
        # Libraries last: one that exists has been filled, see `GalleryTree.ensure`.
        changed = sorted(self._dirty.values(), key=lambda e: not e.parent)
        rest = [e for e in changed if e.parent]
        if rest:
            await self.store.write(rest)
        if len(rest) < len(changed):
            await self.store.write(changed[len(rest):])
        self._forget()

    def know(self, entry: GalleryEntry) -> GalleryEntry:
        '''The one object in this draft for an entry that was read from the store.'''
        if entry.id not in self._known:
            self._known[entry.id] = entry
            for folder in entry.dirs:
                self._by_dir[folder] = entry
        return self._known[entry.id]

    def changed(self, entry: GalleryEntry) -> None:
        self._dirty[self.know(entry).id] = entry

    async def children(self, path: str) -> dict[str, GalleryEntry]:
        if path not in self._children:
            loaded = [self.know(e) for e in await self.store.children(path)]
            self._children[path] = {e.name: e for e in loaded if e.visible and e.parent == path}
        return self._children[path]

    async def of_dir(self, folder: str) -> GalleryEntry | None:
        '''The gallery folder that a folder on disk belongs to, even if it is hidden.'''
        if folder not in self._by_dir:
            found = [self.know(e) for e in await self.store.by_dir([folder])]
            self._by_dir[folder] = next((e for e in found if folder in e.dirs), None)
        return self._by_dir[folder]

    def set_dirs(self, entry: GalleryEntry, dirs: Iterable[str]) -> None:
        for folder in entry.dirs:
            if self._by_dir.get(folder) is entry:
                self._by_dir[folder] = None
        entry.dirs = list(dict.fromkeys(dirs))
        for folder in entry.dirs:
            self._by_dir[folder] = entry
        self.changed(entry)

    def _detach(self, entry: GalleryEntry) -> None:
        siblings = self._children.get(entry.parent)
        if siblings is not None and siblings.get(entry.name) is entry:
            del siblings[entry.name]

    def miss(self, entry: GalleryEntry, since: datetime.datetime) -> None:
        self._detach(entry)
        entry.missing_since, entry.deletion_job = since, None
        self.changed(entry)

    async def free_name(self, parent: str, name: str, entry: GalleryEntry) -> str:
        '''`name`, or a numbered one if something other than `entry` has it.'''
        siblings = await self.children(parent)
        candidate, n = name, 0
        while (taken := siblings.get(candidate)) is not None and taken.id != entry.id:
            n += 1
            candidate = numbered(name, n, entry.is_folder)
        return candidate

    async def show(self, entry: GalleryEntry, parent: str, name: str) -> None:
        '''Put a new, moved or hidden entry into an existing folder, under a number if the name is taken.'''
        entry = self.know(entry)
        name = await self.free_name(parent, name, entry)
        self._detach(entry)
        entry.path = _join(parent, name)
        entry.removed_at = entry.removal = entry.missing_since = entry.deletion_job = None
        (await self.children(parent))[name] = entry
        if entry.is_folder and not entry.dirs and parent:
            self.set_dirs(entry, [await self._unused_dir(parent, name)])
        self.changed(entry)

    async def folder(self, path: str) -> GalleryEntry:
        '''The folder at a gallery path, made or brought back (without its contents) if it isn't there.'''
        parent, _, name = path.rpartition("/")
        if not parent:
            return await self._library(name)
        above = await self.folder(parent)
        existing = (await self.children(above.path)).get(name)
        if existing is not None and existing.is_folder:
            return existing
        hidden = [self.know(e) for e in await self.store.hidden_at([_join(above.path, name)])]
        entry = next((e for e in hidden if e.is_folder and not e.visible), None)
        if entry is None:
            entry = GalleryEntry(kind="folder", path=path, from_disk=False)
        await self.show(entry, above.path, name)
        return entry

    async def _library(self, name: str) -> GalleryEntry:
        library = self.libraries.get(name)
        if library is None:
            raise PathOutsideRootError(f"There is no library named {name!r}.")
        entry = (await self.children("")).get(name)
        if entry is None:
            hidden = [self.know(e) for e in await self.store.hidden_at([name])]
            entry = next(iter(hidden), None) or GalleryEntry(kind="folder", path=name)
            await self.show(entry, "", name)
        if library.path_str not in entry.dirs:
            self.set_dirs(entry, [library.path_str, *entry.dirs])
        return entry

    async def _unused_dir(self, parent: str, name: str) -> str:
        '''A folder on disk for a gallery folder that has none yet. It is only made once something is stored in it.'''
        above = await self.folder(parent)
        n = 0
        while True:
            candidate = os.path.join(above.dirs[0], numbered(name, n, folder=True) if n else name)
            if await self.of_dir(candidate) is None and not os.path.isfile(candidate):
                return candidate
            n += 1

    def place_of(self, entry: GalleryEntry, on_disk: str | None = None) -> tuple[str, str]:
        '''The folder and name an entry had in the gallery, or has on disk if its library in the gallery is gone.'''
        path = entry.path
        if self.libraries.get(path.partition("/")[0]) is None:
            place = self.libraries.rel(Path(on_disk or entry.file or entry.dirs[0]))
            path = place if "/" in place else _join(place, entry.name)
        parent, _, name = path.rpartition("/")
        return parent, name

    async def in_default_place(self, entry: GalleryEntry) -> bool:
        '''Whether an item is where the disk would put it, so nobody chose its place.'''
        on_disk = entry.file or next(iter(entry.dirs), None)
        if on_disk is None:
            return False
        above, name = os.path.split(on_disk)
        folder = await self.of_dir(above)
        return folder is not None and entry.path == _join(folder.path, name)

    async def folder_of_dir(self, folder: str, successors: dict[str, str]) -> GalleryEntry:
        '''The visible gallery folder for new files in a folder on disk.

        `successors` maps renamed folders on disk to their old paths, so that one the user has placed stays there.
        '''
        entry = await self.of_dir(folder)
        if entry is not None:
            if not entry.visible:
                parent, name = self.place_of(entry, folder)
                await self.show(entry, (await self.folder(parent)).path, name)
            return entry
        library = self.libraries.find(Path(folder))
        assert library is not None
        if folder == library.path_str:
            return await self._library(library.name)
        if (old := successors.get(folder)) is not None:
            entry = await self.of_dir(old)
            if entry is not None and entry.removed_at is None and not await self.in_default_place(entry):
                self.set_dirs(entry, [folder, *(d for d in entry.dirs if d != old)])
                if not entry.visible:
                    parent, name = self.place_of(entry, folder)
                    await self.show(entry, (await self.folder(parent)).path, name)
                return entry
        above = await self.folder_of_dir(os.path.dirname(folder), successors)
        name = os.path.basename(folder)
        entry = (await self.children(above.path)).get(name)
        if entry is not None and entry.is_folder:
            self.set_dirs(entry, [*entry.dirs, folder])
            return entry
        entry = GalleryEntry(kind="folder", path=_join(above.path, name), dirs=[folder])
        await self.show(entry, above.path, name)
        return entry


class _Scanned(typing.NamedTuple):
    kind: EntryKind
    size: int
    mtime: float
    hash: str | None = None
    res: tuple[int, int] | None = None


def _scanned_files(docs: Iterable[MediaDirIndexDoc]) -> dict[str, _Scanned]:
    found: dict[str, _Scanned] = {}
    for doc in docs:
        for v in doc.video_files.values():
            found[v.path_str] = _Scanned("video", v.stat.st_size, v.stat.st_mtime, v.file_hash)
        for i in doc.image_files.values():
            found[i.path_str] = _Scanned("image", i.stat.st_size, i.stat.st_mtime, None, i.res)
        for o in doc.other_files.values():
            found[o.path_str] = _Scanned("other", o.stat.st_size, o.stat.st_mtime)
    return found


def _identity(file: _Scanned | GalleryEntry) -> tuple[object, ...] | None:
    '''What stays the same when a file is moved or renamed on disk; None if that can't be told.'''
    if not file.size:
        return None
    return ("video", file.hash) if file.kind == "video" else (file.kind, file.size, round(file.mtime, 3))


@dataclasses.dataclass(frozen=True)
class GalleryTree:
    '''Where everything is in the gallery, and which file on disk it stands for.

    A library starts out as a mirror of its folder. After that the user's changes and the disk are independent: moving,
    renaming and removing items only changes the tree, and `sync` brings in what changed on disk. Items that nobody
    moved keep following the disk; the others stay where the user put them.
    '''

    libraries: Libraries
    store: TreeStore
    dirs: ScannedFolders
    favorites: FolderFavorites

    # ------------------------------------------------------------ Reading

    async def folder(self, path: str) -> GalleryEntry | None:
        '''The folder at a gallery path. A library that wasn't scanned yet is an empty folder.'''
        path = self.libraries.gallery_path(path)
        entry = (await self.store.at([path])).get(path)
        if entry is not None:
            return entry if entry.is_folder else None
        library = self.libraries.get(path)
        return None if library is None else GalleryEntry(kind="folder", path=path, dirs=[library.path_str])

    async def file(self, path: str) -> GalleryEntry | None:
        path = self.libraries.gallery_path(path)
        entry = (await self.store.at([path])).get(path)
        return entry if entry is not None and entry.file is not None else None

    async def children(self, path: str) -> list[GalleryEntry]:
        return await self.store.children(path)

    async def beneath(self, path: str, kinds: Sequence[EntryKind] | None = None) -> list[GalleryEntry]:
        '''Everything below a gallery folder; below every library at the top level.'''
        if self.libraries.is_top(path):
            return [e for r in self.libraries.items for e in await self.store.beneath(r.name, kinds)]
        return await self.store.beneath(self.libraries.gallery_path(path), kinds)

    async def videos_at(self, paths: Iterable[str]) -> list[tuple[str, list[GalleryEntry]]]:
        '''The videos at each gallery path: the video itself, or every video beneath a folder, sorted by path.'''
        wanted = [(path, self.libraries.gallery_path(path)) for path in paths]
        exact = await self.store.at({normal for _, normal in wanted})
        found: list[tuple[str, list[GalleryEntry]]] = []
        for path, normal in wanted:
            entry = exact.get(normal)
            if entry is not None and entry.kind == "video":
                found.append((path, [entry]))
            elif entry is not None and not entry.is_folder:
                found.append((path, []))
            else:
                found.append((path, sorted(await self.beneath(normal, ["video"]), key=lambda e: e.path.lower())))
        return found

    async def videos(self, paths: Collection[str]) -> dict[str, GalleryEntry]:
        '''The videos at exactly these gallery paths.'''
        return {p: e for p, e in (await self.store.at(paths)).items() if e.kind == "video" and self._listed(e)}

    async def videos_by_hash(self, hashes: Collection[str]) -> list[GalleryEntry]:
        return [e for e in await self.store.videos_by_hash(hashes) if self._listed(e)]

    async def locate_videos(self, known: Iterable[tuple[str, str]]) -> dict[str, GalleryEntry]:
        '''Where videos are now, by the hash and gallery path they were last seen with. The result is by that hash.

        A video is recognized by its hash wherever it is; one that was changed in place, which gives it another hash,
        by its path. Videos that can't be found are left out.
        '''
        paths = dict(known)
        at_path = await self.videos(set(paths.values()))
        found = {h: at_path[p] for h, p in paths.items() if p in at_path and at_path[p].hash == h}
        if missing := paths.keys() - found.keys():
            for entry in sorted(await self.videos_by_hash(missing), key=lambda e: e.path):
                found.setdefault(entry.hash or "", entry)
            for file_hash, path in paths.items():
                if file_hash not in found and path in at_path:
                    found[file_hash] = at_path[path]
        return found

    async def file_by_id(self, entry_id: str, path: str | None = None) -> GalleryEntry | None:
        '''The file with this entry ID wherever it was moved, or else the one at `path`.'''
        def usable(entry: GalleryEntry | None) -> bool:
            return entry is not None and entry.visible and entry.file is not None and self._listed(entry)

        entry = await self.store.get(entry_id)
        if not usable(entry) and path is not None:
            entry = (await self.store.at([path])).get(path)
        return entry if usable(entry) else None

    def _listed(self, entry: GalleryEntry) -> bool:
        return self.libraries.get(entry.path.partition("/")[0]) is not None

    async def folder_path_of_dir(self, folder: Path) -> str | None:
        '''The gallery folder that shows the new files of a folder on disk.'''
        entry = next(iter(await self.store.by_dir([str(folder)])), None)
        return entry.path if entry is not None and entry.visible else None

    async def path_of_file(self, file: Path) -> str | None:
        entry = next(iter(await self.store.by_file([str(file)])), None)
        return entry.path if entry is not None and entry.visible else None

    async def shown_and_removed(self, files: Collection[Path]) -> tuple[set[Path], set[Path]]:
        '''Which of some files on disk the gallery shows, and which were removed from it.'''
        entries = [e for e in await self.store.by_file([str(f) for f in files]) if e.file is not None]
        return (
            {Path(e.file) for e in entries if e.visible and e.file},
            {Path(e.file) for e in entries if e.removed_at is not None and e.file},
        )

    async def disk_folders(self, path: str) -> list[Path]:
        '''The outermost existing folders on disk that hold what a gallery folder shows.'''
        if self.libraries.is_top(path):
            entries = [GalleryEntry(kind="folder", path=r.name, dirs=[r.path_str]) for r in self.libraries.items]
        else:
            folder = await self.folder(path)
            if folder is None:
                raise MediaFileNotFoundError(f"Folder not found: {path}")
            entries = [folder, *await self.store.beneath(folder.path)]
        found = {d for e in entries for d in e.dirs} | {os.path.dirname(e.file) for e in entries if e.file is not None}
        inside = [Path(d) for d in found if self.libraries.find(Path(d)) is not None]

        def outermost() -> list[Path]:
            kept: set[Path] = set()
            for candidate in sorted(inside, key=lambda p: len(p.parts)):
                if kept.isdisjoint((candidate, *candidate.parents)) and candidate.is_dir():
                    kept.add(candidate)
            return sorted(kept)

        return await asyncio.to_thread(outermost)

    async def snapshot(self) -> list[GalleryEntry]:
        '''A deep, complete copy of every entry, in stable order.'''
        return sorted((e.model_copy(deep=True) for e in await self.store.everything()), key=lambda e: e.id)

    async def rollback_snapshot(
        self, expected: Iterable[GalleryEntry], target: Iterable[GalleryEntry],
    ) -> list[GalleryEntry]:
        '''Atomically restore an exact tree state, but only if `expected` is still the complete current state.'''
        expected_entries, target_entries = list(expected), list(target)
        expected_ids = {entry.id: entry for entry in expected_entries}
        target_ids = {entry.id: entry for entry in target_entries}
        if len(expected_ids) != len(expected_entries) or len(target_ids) != len(target_entries):
            raise InvalidGalleryChangeError("A gallery snapshot contains duplicate entry IDs.")
        async with self.store.lock():
            current = await self.store.everything()
            current_ids = {entry.id: entry for entry in current}
            if len(current_ids) != len(current) or current_ids != expected_ids:
                raise GalleryConflictError("The gallery changed after this history entry was recorded.")
            await self.store.delete(current_ids)
            try:
                if target_entries:
                    await self.store.write(e.model_copy(deep=True) for e in target_entries)
                restored = await self.store.everything()
                if {entry.id: entry for entry in restored} != target_ids:
                    raise GalleryConflictError("The gallery could not be restored to the exact recorded state.")
            except Exception:
                await self.store.delete(target_ids)
                await self.store.write(entry.model_copy(deep=True) for entry in current)
                raise
        return sorted((e.model_copy(deep=True) for e in target_entries), key=lambda e: e.id)

    # ------------------------------------------------------------ Changes by the user

    async def create_folder(self, path: str) -> str:
        path = self._target_folder(path)
        async with self.store.lock():
            if path in await self.store.at([path]):
                raise GalleryConflictError(f"{path} already exists.")
            draft = self._draft()
            entry = await draft.folder(path)
            await draft.save()
        return entry.path

    async def move(self, paths: Sequence[str], dest: str) -> list[Relocated]:
        '''Move items into a gallery folder, which is made if necessary.

        A folder is merged with one that has the same name there; a file gets a number if its name is taken.
        '''
        dest = self._target_folder(dest)
        async with self.store.lock():
            items = await self._items(paths, "moved")
            for item in items:
                if item.is_folder and (dest == item.path or _beneath(dest, item.path)):
                    raise InvalidGalleryChangeError(f"{item.path} can't be moved into itself.")
            draft = self._draft()
            target = (await draft.folder(dest)).path
            moved: list[Relocated] = []
            for item in items:
                if item.parent == target:
                    continue
                wanted = _join(target, item.name)
                moved.append(Relocated(item.path, await self._relocate(draft, item, target, item.name), wanted))
            await draft.save()
        await self._move_favorites(items, moved)
        return moved

    async def rename(self, path: str, name: str) -> Relocated:
        name = check_item_name(name)
        async with self.store.lock():
            [item] = await self._items([path], "renamed")
            old = item.path
            wanted = _join(item.parent, name)
            self._check_length(wanted)
            if item.file is not None and Path(name).suffix.lower() != (suffix := Path(item.file).suffix).lower():
                raise InvalidGalleryChangeError(f"Keep the file extension {suffix}." if suffix else "This file has no extension; don't add one.")
            if name == item.name:
                return Relocated(old, old, old)
            if wanted in await self.store.at([wanted]):
                raise GalleryConflictError(f"{wanted} already exists.")
            draft = self._draft()
            new = await self._relocate(draft, item, item.parent, name)
            await draft.save()
        renamed = Relocated(old, new, wanted)
        await self._move_favorites([item], [renamed])
        return renamed

    async def remove(self, paths: Sequence[str]) -> list[Removal]:
        '''Take items out of the gallery. Their files stay on disk, and `restore` undoes it.'''
        async with self.store.lock():
            items = await self._items(paths, "removed")
            now, ids = _now(), []
            for item in items:
                ids.append(uuid.uuid4().hex)
                await self.store.hide(item.path, now, ids[-1])
            entries = await self.store.removed(ids)
        return _removals(entries)

    async def removals(self) -> list[Removal]:
        '''What was removed and is still on disk, most recent first.'''
        return _removals(e for e in await self.store.removed() if self._known_library(e))

    async def restore(self, ids: Collection[str]) -> list[str]:
        '''Bring removed items back to where they were, and return their paths.'''
        async with self.store.lock():
            entries = await self.store.removed(ids)
            if missing := set(ids) - {e.removal for e in entries}:
                raise MediaFileNotFoundError(f"{len(missing)} removed item(s) no longer exist or were restored already.")
            draft = self._draft()
            restored: dict[str, list[str]] = collections.defaultdict(list)
            gone: list[str] = []
            places: dict[str, str] = {}  # old folder path -> where that folder is now
            for entry in sorted((draft.know(e) for e in entries), key=lambda e: (e.path.count("/"), not e.is_folder)):
                old, removal = entry.path, typing.cast(str, entry.removal)
                if entry.missing_since is not None:
                    # Not on disk at the moment: it returns by itself with the scan that finds it.
                    entry.removed_at = entry.removal = entry.deletion_job = None
                    draft.changed(entry)
                    continue
                above, name = draft.place_of(entry)
                parent = places.get(entry.parent) or (await draft.folder(above)).path
                same = (await draft.children(parent)).get(name)
                if entry.is_folder and same is not None and same.is_folder:
                    draft.set_dirs(same, [*same.dirs, *entry.dirs])
                    draft.set_dirs(entry, [])
                    gone.append(entry.id)
                    places[old] = same.path
                else:
                    await draft.show(entry, parent, name)
                    if entry.is_folder:
                        places[old] = entry.path
                restored[removal].append(places.get(old, entry.path))
            await draft.save()
            await self.store.delete(gone)
        return [os.path.commonpath(paths) for paths in restored.values()]

    def _known_library(self, entry: GalleryEntry) -> bool:
        on_disk = entry.file or next(iter(entry.dirs), None)
        return self._listed(entry) if on_disk is None else self.libraries.find(Path(on_disk)) is not None

    def _draft(self) -> _Draft:
        return _Draft(self.store, self.libraries)

    def _target_folder(self, path: str) -> str:
        try:
            path = self.libraries.gallery_path(path)
        except PathOutsideRootError as e:
            raise InvalidGalleryChangeError(str(e)) from e
        if path == ".":
            raise InvalidGalleryChangeError("Choose a folder inside a library; the top level only lists the libraries.")
        for name in path.split("/")[1:]:
            check_item_name(name)
        self._check_length(path)
        return path

    @staticmethod
    def _check_length(path: str) -> None:
        if len(path.encode()) > MAX_PATH_BYTES:
            raise InvalidGalleryChangeError("The path would be too long.")

    async def _items(self, paths: Sequence[str], action: str) -> list[GalleryEntry]:
        '''The entries at `paths`, without the ones inside others, which go with them.'''
        wanted = list(dict.fromkeys(self.libraries.gallery_path(p) for p in paths))
        if any("/" not in p for p in wanted):
            raise InvalidGalleryChangeError(f"A library can't be {action} here. Libraries are managed in Admin.")
        entries = await self.store.at(wanted)
        for path in wanted:
            if path not in entries:
                raise MediaFileNotFoundError(f"Not found: {path}. It may have been moved or removed.")
        chosen = set(wanted)

        def inside_another(path: str) -> bool:
            parts = path.split("/")
            return any("/".join(parts[:n]) in chosen for n in range(1, len(parts)))

        return [entries[p] for p in wanted if not inside_another(p)]

    async def _relocate(self, draft: _Draft, item: GalleryEntry, parent: str, name: str) -> str:
        '''Move an item into another folder, or give it another name, and return its new path.'''
        self._check_length(_join(parent, name))
        if not item.is_folder:
            entry = draft.know(item)
            await draft.show(entry, parent, name)
            return entry.path
        existing = (await draft.children(parent)).get(name)
        if existing is not None and existing.is_folder and existing.id != item.id:
            return await self._merge(draft, item.path, existing.path)
        new = _join(parent, await draft.free_name(parent, name, item))
        await draft.save()
        await self.store.move_subtree(item.path, new)
        return new

    async def _merge(self, draft: _Draft, source: str, target: str) -> str:
        await draft.save()
        for child in await self.store.children(source):
            existing = (await draft.children(target)).get(child.name)
            if existing is not None and existing.path == source:
                # Merging `a/b` into `a`, where `a/b/b` would land on the folder that is being emptied.
                await self._relocate(draft, child, target, await draft.free_name(target, child.name, child))
            else:
                await self._relocate(draft, child, target, child.name)
        await draft.save()
        both = await self.store.at([source, target])
        merged = draft.know(both[target])
        emptied = draft.know(both[source])
        dirs = emptied.dirs
        draft.set_dirs(emptied, [])
        draft.set_dirs(merged, [*merged.dirs, *dirs])
        await draft.save()
        await self.store.delete([emptied.id])
        # What is left has been removed or is missing, and would be restored to here.
        await self.store.move_subtree(source, target)
        return target

    async def _move_favorites(self, items: Iterable[GalleryEntry], moved: Iterable[Relocated]) -> None:
        folders = {i.path for i in items if i.is_folder}
        for old, new, _ in moved:
            if old in folders and old != new:
                await self.favorites.move_prefix(old, new)

    # ------------------------------------------------------------ Changes on disk

    async def ensure(self) -> None:
        '''Build the tree of libraries that were scanned before the gallery had one.'''
        existing = await self.store.at([r.name for r in self.libraries.items])
        for library in self.libraries.items:
            if library.name not in existing:
                await self.sync(library.path)

    async def sync(self, root: Path) -> None:
        '''Bring in what the last scan found at and beneath a folder on disk.'''
        library = self.libraries.find(root)
        if library is None:
            return
        docs = await self.dirs.find_by_path_prefix(root)
        scanned, folders = _scanned_files(docs), {d.path_str for d in docs}
        async with self.store.lock():
            draft = self._draft()
            await draft.folder(library.name)
            known = [draft.know(e) for e in await self.store.on_disk(root)]
            files = {e.file: e for e in known if e.file is not None}
            new = {f: s for f, s in scanned.items() if f not in files}
            missing = [draft.know(e) for e in await self.store.missing()]
            moved = await self._moved_on_disk(draft, new, [
                *(e for f, e in files.items() if f not in scanned), *(e for e in missing if e.file not in scanned),
            ])
            successors = await asyncio.to_thread(
                self._renamed_folders, {f: typing.cast(str, e.file) for f, e in moved.items()},
            )
            for file, entry in files.items():
                if file in scanned:
                    await self._refresh(draft, entry, scanned[file])
            for file, info in new.items():
                await self._place(draft, file, info, moved.get(file), successors)

            now = _now()
            for file, entry in files.items():
                if entry.file == file and file not in scanned and entry.missing_since is None:
                    draft.miss(entry, now)
            for entry in sorted((e for e in known if e.is_folder), key=lambda e: e.path.count("/"), reverse=True):
                if (
                    entry.visible and entry.from_disk and entry.parent
                    and folders.isdisjoint(entry.dirs)
                    and all(Path(d).is_relative_to(root) for d in entry.dirs)
                    and not await draft.children(entry.path)
                ):
                    draft.miss(entry, now)
            await draft.save()
            await self.store.delete([
                e.id for e in missing
                if e.missing_since is not None and e.missing_since < now - KEEP_MISSING and self._known_library(e)
            ])

    async def _moved_on_disk(
        self, draft: _Draft, new: dict[str, _Scanned], gone: Iterable[GalleryEntry],
    ) -> dict[str, GalleryEntry]:
        '''The entries of files that were moved or renamed on disk, by their new path.'''
        pool: dict[tuple[object, ...], dict[str, GalleryEntry]] = collections.defaultdict(dict)

        def offer(entry: GalleryEntry) -> None:
            if entry.file is not None and (identity := _identity(entry)) is not None:
                pool[identity][entry.id] = entry

        for entry in gone:
            offer(entry)
        # Files that were moved here from a folder that wasn't scanned since.
        same = [draft.know(e) for e in await self.store.by_hash({s.hash for s in new.values() if s.hash})]
        for entry in await asyncio.to_thread(lambda: [e for e in same if self._left_disk(e)]):
            offer(entry)
        files: dict[tuple[object, ...], list[str]] = collections.defaultdict(list)
        for file, info in new.items():
            if (identity := _identity(info)) in pool and identity is not None:
                files[identity].append(file)
        moved: dict[str, GalleryEntry] = {}
        for identity, copies in files.items():
            # Copies of one file are told apart by as much of their path as stayed the same. If that doesn't decide it,
            # what the user can see comes first, so that no copy is hidden instead of a removed one. Under another name,
            # a file is not taken for a removed one at all: showing it again is better than hiding something new.
            pairs = sorted(
                (-same, e.removed_at is not None, file, e.id)
                for file in copies for e in pool[identity].values()
                if (same := _common_ending(file, typing.cast(str, e.file))) or e.removed_at is None
            )
            taken: set[str] = set()
            for _, _, file, entry_id in pairs:
                if file not in moved and entry_id not in taken:
                    moved[file] = pool[identity][entry_id]
                    taken.add(entry_id)
        return moved

    def _left_disk(self, entry: GalleryEntry) -> bool:
        if entry.file is None:
            return False
        library = self.libraries.find(Path(entry.file))
        # A library that can't be reached at the moment hasn't lost its files.
        return library is not None and library.path.is_dir() and not os.path.lexists(entry.file)

    def _renamed_folders(self, moved: dict[str, str]) -> dict[str, str]:
        '''What each new folder on disk was called, judging by the files (new path -> old path) that are in it now.'''
        exists: dict[str, bool] = {}

        def gone(folder: str) -> bool:
            if folder not in exists:
                exists[folder] = self.libraries.find(Path(folder)) is None or os.path.isdir(folder)
            return not exists[folder]

        successors: dict[str, str] = {}
        for new, old in moved.items():
            new_folder, old_folder = os.path.dirname(new), os.path.dirname(old)
            while new_folder not in successors and new_folder != old_folder and gone(old_folder):
                if self.libraries.is_root(Path(new_folder)) or self.libraries.is_root(Path(old_folder)):
                    break  # libraries are not renamed on disk
                successors[new_folder] = old_folder
                if os.path.basename(new_folder) != os.path.basename(old_folder):
                    break
                new_folder, old_folder = os.path.dirname(new_folder), os.path.dirname(old_folder)
        return successors

    async def _refresh(self, draft: _Draft, entry: GalleryEntry, info: _Scanned) -> None:
        '''Update the entry of a file that is where it was.'''
        before = (entry.kind, entry.size, entry.mtime, entry.hash, entry.res)
        replaced = entry.removed_at is not None and (
            entry.hash != info.hash if info.kind == "video" else entry.size != info.size
        )
        entry.kind, entry.size, entry.mtime, entry.hash, entry.res = info
        if (info.kind, info.size, info.mtime, info.hash, info.res) != before:
            entry.deletion_job = None  # that was for the file as it was
            draft.changed(entry)
        if replaced:
            # Another file has taken the place of a removed one, and nobody removed that.
            folder = await draft.folder_of_dir(os.path.dirname(typing.cast(str, entry.file)), {})
            await draft.show(entry, folder.path, os.path.basename(typing.cast(str, entry.file)))
        elif entry.missing_since is not None:
            await self._return(draft, entry)

    async def _return(self, draft: _Draft, entry: GalleryEntry) -> None:
        '''Put an entry whose file is back where it was, unless the user removed it.'''
        if entry.removed_at is not None:
            entry.missing_since = entry.deletion_job = None
            draft.changed(entry)
            return
        parent, name = draft.place_of(entry)
        await draft.show(entry, (await draft.folder(parent)).path, name)

    async def _place(
        self, draft: _Draft, file: str, info: _Scanned, entry: GalleryEntry | None, successors: dict[str, str],
    ) -> None:
        '''Add a file that is new in its place on disk.'''
        kind, size, mtime, file_hash, res = info
        folder_on_disk, name = os.path.split(file)
        if entry is None:
            folder = await draft.folder_of_dir(folder_on_disk, successors)
            await draft.show(
                GalleryEntry(kind=kind, path=_join(folder.path, name), file=file, hash=file_hash, size=size, mtime=mtime, res=res),
                folder.path, name,
            )
            return
        follows_disk = await draft.in_default_place(entry)
        entry.file, entry.size, entry.mtime, entry.hash, entry.res = file, size, mtime, file_hash, res
        entry.deletion_job = None
        draft.changed(entry)
        if entry.removed_at is None and follows_disk:
            folder = await draft.folder_of_dir(folder_on_disk, successors)
            await draft.show(entry, folder.path, name)
        elif entry.missing_since is not None:
            await self._return(draft, entry)

    # ------------------------------------------------------------ Libraries

    async def library_added(self, name: str) -> None:
        '''Bring back the arrangement of a library that was removed earlier and is added again.'''
        library = self.libraries.get(name)
        assert library is not None
        async with self.store.lock():
            hidden = [e for e in await self.store.in_place(name) if e.missing_since is not None and e.is_folder]
            back = [e for e in hidden if any(Path(d).is_relative_to(library.path) for d in e.dirs)]
            root = next((e for e in back if e.path == name), None)
            if root is not None:
                # Only what went away together with the library. Other folders were missing before.
                removed_at, now = root.missing_since, _now()
                files = [e for e in await self.store.on_disk(library.path) if e.file is not None and e.missing_since is not None]
                for file in files:
                    file.missing_since = now  # they haven't been looked for since, so they don't expire yet
                folders = [e for e in back if e.missing_since == removed_at]
                for folder in folders:
                    folder.missing_since = None
                await self.store.write([*files, *folders])
            await self.store.delete([e.id for e in hidden if e not in back])
        await self.sync(library.path)

    async def check_library_removal(self, name: str) -> None:
        '''Refuse to remove a library while the gallery shows files of other libraries in it.'''
        library = self.libraries.get(name)
        assert library is not None
        foreign = [
            e for e in await self.store.beneath(name)
            if e.file is not None and not Path(e.file).is_relative_to(library.path)
        ]
        if foreign:
            raise LibraryConflictError(
                f"{len(foreign)} file(s) from other libraries are in {name!r} in the gallery, e.g. {foreign[0].path}. "
                "Move them to another library first."
            )

    async def library_removed(self, name: str, root: Path) -> None:
        '''Hide a library's files wherever they are, keeping their places for when it is added again.'''
        async with self.store.lock():
            now = _now()
            entries = {e.id: e for e in await self.store.in_place(name) if e.is_folder}
            entries |= {e.id: e for e in await self.store.on_disk(root) if e.file is not None}
            hidden = [e for e in entries.values() if e.missing_since is None]
            for entry in hidden:
                entry.missing_since, entry.deletion_job = now, None
            await self.store.write(hidden)
            # Folders of this library that were moved to others stay there, with a place on disk that still exists.
            draft = self._draft()
            elsewhere = [draft.know(e) for e in await self.store.on_disk(root) if e.is_folder and e.id not in entries]
            for entry in elsewhere:
                draft.set_dirs(entry, [d for d in entry.dirs if not Path(d).is_relative_to(root)])
            # Parents first: the place of a folder is made from that of its parent.
            for entry in sorted(elsewhere, key=lambda e: e.path.count("/")):
                if entry.visible and not entry.dirs:
                    draft.set_dirs(entry, [await draft._unused_dir(entry.parent, entry.name)])
            await draft.save()

    # ------------------------------------------------------------ Applying the gallery to the disk

    async def file_moved(self, entry_id: str, old: str, new: str) -> bool:
        '''Record that a file was moved on disk to match the gallery.'''
        async with self.store.lock():
            entry = await self.store.get(entry_id)
            if entry is None or entry.file != old:
                return False
            # Nothing was at `new`, so an entry that says otherwise is out of date.
            await self.store.delete([e.id for e in await self.store.by_file([new]) if e.id != entry_id])
            entry.file = new
            await self.store.write([entry])
        return True

    async def approve_deletions(self, ids: Collection[str], job_id: str) -> None:
        '''Allow one job to delete the files of these removed items, as they are now.'''
        async with self.store.lock():
            await self.store.approve_deletion(ids, job_id)

    async def delete_removed_file(
        self, entry_id: str, job_id: str, delete: Callable[[GalleryEntry], str | None],
    ) -> str | None:
        '''Delete the file of a removed item with `delete`, which returns a reason if it can't. Returns why it was kept.'''
        # The lock is held throughout, so that the item can't be restored between the check and the deletion.
        async with self.store.lock():
            entry = await self.store.get(entry_id)
            if entry is None or entry.removed_at is None or entry.missing_since is not None or entry.deletion_job != job_id:
                return "It was restored or changed after the review."
            if (reason := await asyncio.to_thread(delete, entry)) is None:
                await self.store.delete([entry_id])
        return reason

    async def folders_applied(self, placed: dict[str, str]) -> None:
        '''Record the folders on disk (by gallery path) that now correspond to gallery folders.'''
        async with self.store.lock():
            draft = self._draft()
            entries = {p: draft.know(e) for p, e in (await self.store.at(placed)).items() if e.is_folder}
            for path, folder in placed.items():
                if path not in entries:
                    continue
                owner = await draft.of_dir(folder)
                if owner is not None and owner is not entries[path]:
                    draft.set_dirs(owner, [d for d in owner.dirs if d != folder])
                    if owner.visible and not owner.dirs:
                        draft.set_dirs(owner, [await draft._unused_dir(owner.parent, owner.name)])
                draft.set_dirs(entries[path], [folder])
            for path, entry in entries.items():
                if entry.from_disk and not await draft.children(path):
                    entry.from_disk = False  # a scan doesn't see empty folders, and must not take this one for deleted
                    draft.changed(entry)
            await draft.save()

    async def forget_empty_removals(self) -> None:
        '''Drop removed folders once none of their files are left.'''
        async with self.store.lock():
            entries = await self.store.removed()
            alive = {e.removal for e in entries if e.file is not None}
            await self.store.delete([e.id for e in entries if e.removal not in alive])


def _removals(entries: Iterable[GalleryEntry]) -> list[Removal]:
    groups: dict[str, list[GalleryEntry]] = collections.defaultdict(list)
    for entry in entries:
        if entry.missing_since is None and entry.removal is not None and entry.removed_at is not None:
            groups[entry.removal].append(entry)
    found = []
    for removal, group in groups.items():
        files = [e for e in group if e.file is not None]
        found.append(Removal(
            # The removed folder itself may be back, if something was put in it since.
            id=removal, path=os.path.commonpath([e.path for e in group]),
            kind=group[0].kind if len(group) == 1 else "folder", files=len(files), size=sum(e.size for e in files),
            removed_at=typing.cast(datetime.datetime, group[0].removed_at),
        ))
    return sorted(found, key=lambda r: (r.removed_at, r.path), reverse=True)
