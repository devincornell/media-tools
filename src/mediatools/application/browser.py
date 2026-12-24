from __future__ import annotations

import dataclasses
import datetime
from pathlib import Path
from typing import Literal, Protocol

from ..contracts import FileEntry, FolderFiles, FolderNode, FolderTree
from ..index_db import DirectorySizeRow, MediaDirIndexDoc, MediaDirIndexNotFoundError
from .errors import DirectoryNotIndexedError
from .libraries import Libraries


class FolderIndexReader(Protocol):
    async def directory_sizes(self, prefix: Path) -> list[DirectorySizeRow]: ...
    async def find_by_path(self, path: Path) -> MediaDirIndexDoc | None: ...


@dataclasses.dataclass(frozen=True)
class BrowserService:
    '''Folder tree with recursive sizes and per-folder file listings, read from the index only.'''

    libraries: Libraries
    dirs: FolderIndexReader

    async def tree(self) -> FolderTree:
        rows: dict[Path, DirectorySizeRow] = {}
        for root in self.libraries.roots:
            # A library is listed even before its first scan.
            rows[root] = DirectorySizeRow(path_str=str(root), bytes=0, num_videos=0, num_images=0, num_other=0, num_subdirs=0)
            rows |= {Path(r.path_str): r for r in await self.dirs.directory_sizes(root)}
        parent = {p: self._indexed_ancestor(p, rows) for p in rows}
        size = {p: r.bytes for p, r in rows.items()}
        files = {p: r.num_videos + r.num_images + r.num_other for p, r in rows.items()}
        for p in sorted(rows, key=lambda p: len(p.parts), reverse=True):
            if (up := parent[p]) is not None:
                size[up] += size[p]
                files[up] += files[p]

        total = sum(r.bytes for r in rows.values())
        return FolderTree(
            total_size=total,
            folders=[
                FolderNode(
                    path=".", name="Libraries", parent=None, size=total, direct_size=0, percent=100.0 if total else 0.0,
                    files=sum(r.num_videos + r.num_images + r.num_other for r in rows.values()),
                    num_videos=0, num_images=0, num_other=0, num_subdirs=len(self.libraries.roots),
                ),
                *(FolderNode(
                    path=(rel := self.libraries.rel(p)),
                    name=rel.rsplit("/", 1)[-1],
                    parent="." if (up := parent[p]) is None else self.libraries.rel(up),
                    size=size[p],
                    direct_size=r.bytes,
                    percent=100 * size[p] / total if total else 0.0,
                    files=files[p],
                    num_videos=r.num_videos,
                    num_images=r.num_images,
                    num_other=r.num_other,
                    num_subdirs=r.num_subdirs,
                )
                for p, r in sorted(rows.items())),
            ],
        )

    async def files(self, rel_path: str) -> FolderFiles:
        if self.libraries.is_top(rel_path):
            return FolderFiles(path=".", files=[])
        path = self.libraries.resolve(rel_path)
        try:
            doc = await self.dirs.find_by_path(path)
        except MediaDirIndexNotFoundError:
            doc = None
        if doc is None:
            if self.libraries.is_root(path):  # added, but not scanned yet
                return FolderFiles(path=self.libraries.rel(path), files=[])
            raise DirectoryNotIndexedError(f"Folder not indexed: {rel_path}")

        groups: list[tuple[Literal["video", "image", "other"], dict]] = [
            ("video", doc.video_files), ("image", doc.image_files), ("other", doc.other_files),
        ]
        entries = [
            FileEntry(
                name=f.name,
                path=self.libraries.rel(f.path),
                kind=kind,
                size=f.stat.st_size,
                modified=datetime.datetime.fromtimestamp(f.stat.st_mtime, datetime.UTC),
            )
            for kind, group in groups
            for f in group.values()
            if self.libraries.find(f.path) is not None
        ]
        return FolderFiles(path=self.libraries.rel(path), files=sorted(entries, key=lambda e: e.name.lower()))

    def _indexed_ancestor(self, path: Path, indexed: dict[Path, DirectorySizeRow]) -> Path | None:
        '''Nearest ancestor that is in the index (skipping unindexed gaps), or None for a library's own folder.'''
        if self.libraries.is_root(path):
            return None
        return next(ancestor for ancestor in path.parents if ancestor in indexed)
