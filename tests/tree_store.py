'''An in-memory stand-in for the gallery tree's MongoDB collection.'''
from __future__ import annotations

import asyncio
import contextlib
import datetime
from collections.abc import AsyncIterator, Collection, Iterable, Sequence
from pathlib import Path

from mediatools.application.gallery_tree import GalleryTree
from mediatools.application.libraries import Libraries
from mediatools.index_db import EntryKind, GalleryEntry, MediaDirIndexDoc


def _within(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(f"{prefix}/")


class MemoryTree:
    def __init__(self) -> None:
        self.entries: dict[str, GalleryEntry] = {}

    @contextlib.asynccontextmanager
    async def lock(self) -> AsyncIterator[None]:
        yield

    def _all(self) -> list[GalleryEntry]:
        return [e.model_copy(deep=True) for e in self.entries.values()]

    async def get(self, entry_id: str) -> GalleryEntry | None:
        return next((e for e in self._all() if e.id == entry_id), None)

    async def at(self, paths: Collection[str]) -> dict[str, GalleryEntry]:
        return {e.path: e for e in self._all() if e.visible and e.path in paths}

    async def children(self, path: str) -> list[GalleryEntry]:
        return [e for e in self._all() if e.visible and e.parent == path]

    async def beneath(self, path: str, kinds: Sequence[EntryKind] | None = None) -> list[GalleryEntry]:
        return [e for e in self._all() if e.visible and e.path.startswith(f"{path}/") and (not kinds or e.kind in kinds)]

    async def videos_by_hash(self, hashes: Collection[str]) -> list[GalleryEntry]:
        return [e for e in self._all() if e.visible and e.kind == "video" and e.hash in hashes]

    async def by_hash(self, hashes: Collection[str]) -> list[GalleryEntry]:
        return [e for e in self._all() if e.hash in hashes]

    async def by_file(self, files: Collection[str]) -> list[GalleryEntry]:
        return [e for e in self._all() if e.file in files]

    async def by_dir(self, dirs: Collection[str]) -> list[GalleryEntry]:
        return [e for e in self._all() if set(e.dirs) & set(dirs)]

    async def on_disk(self, root: Path) -> list[GalleryEntry]:
        return [e for e in self._all() if any(_within(p, str(root)) for p in [*e.dirs, *([e.file] if e.file else [])])]

    async def hidden_at(self, paths: Collection[str]) -> list[GalleryEntry]:
        return [e for e in self._all() if not e.visible and e.path in paths]

    async def missing(self) -> list[GalleryEntry]:
        return [e for e in self._all() if e.missing_since]

    async def removed(self, removals: Collection[str] | None = None) -> list[GalleryEntry]:
        return [e for e in self._all() if e.removed_at and (removals is None or e.removal in removals)]

    async def in_place(self, path: str) -> list[GalleryEntry]:
        return [e for e in self._all() if _within(e.path, path)]

    async def everything(self) -> list[GalleryEntry]:
        return self._all()

    def _check(self) -> None:
        shown = [e.path for e in self.entries.values() if e.visible]
        assert len(shown) == len(set(shown)), "two visible entries share a path"

    async def write(self, entries: Iterable[GalleryEntry]) -> None:
        for e in entries:
            self.entries[e.id] = e.model_copy(deep=True)
        self._check()

    async def delete(self, ids: Collection[str]) -> int:
        return sum(self.entries.pop(i, None) is not None for i in ids)

    async def move_subtree(self, old: str, new: str) -> None:
        for e in self.entries.values():
            if _within(e.path, old):
                e.path = new + e.path[len(old):]
        self._check()

    async def hide(self, path: str, removed_at: datetime.datetime, removal: str) -> None:
        for e in self.entries.values():
            if _within(e.path, path) and e.removed_at is None:
                e.removed_at, e.removal = removed_at, removal


    async def approve_deletion(self, ids: Collection[str], job_id: str) -> None:
        for e in self.entries.values():
            if e.id in ids and e.removed_at and not e.missing_since:
                e.deletion_job = job_id


class ScannedDocs:
    def __init__(self, docs: list[MediaDirIndexDoc]):
        self.docs = docs

    async def find_by_path_prefix(self, prefix: Path) -> list[MediaDirIndexDoc]:
        return [d for d in self.docs if _within(d.path_str, str(prefix))]


class NoFavorites:
    async def move_prefix(self, old: str, new: str) -> int:
        return 0


def filled_tree(libraries: Libraries, docs: list[MediaDirIndexDoc]) -> GalleryTree:
    '''A gallery that shows these scanned folders.'''
    tree = GalleryTree(libraries=libraries, store=MemoryTree(), dirs=ScannedDocs(docs), favorites=NoFavorites())
    asyncio.run(tree.ensure())
    return tree
