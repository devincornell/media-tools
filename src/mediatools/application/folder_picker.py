from __future__ import annotations

import asyncio
import dataclasses
import os
from pathlib import Path

from ..contracts.picker import (
    PickerDir,
    PickerFile,
    PickerListing,
    PickerRoot,
    PickerScope,
)
from .errors import InvalidJobRequestError, MediaFileNotFoundError, PathOutsideRootError
from .libraries import Libraries
from .media_jobs.fileops import user_name
from .site_settings import LiveSettings

MAX_FILE_COUNT = 10_000
VIDEO_SUFFIXES = frozenset({".mp4", ".m4v", ".mov", ".avi", ".mkv", ".webm", ".mts", ".m2ts", ".ts", ".wmv", ".flv", ".mpg", ".mpeg"})


@dataclasses.dataclass(frozen=True)
class FolderPicker:
    '''Live folder listings for choosing paths, confined to the libraries, the copy source roots and the folders the server may use.'''

    libraries: Libraries
    settings: LiveSettings
    allowed_roots: tuple[Path, ...] = ()

    def roots(self) -> list[PickerRoot]:
        return [
            *(PickerRoot(scope="gallery", path=str(r.path), name=r.name) for r in self.libraries.items),
            *(PickerRoot(scope="source", path=str(r), name=None) for r in self.settings.copy_source_roots),
            *(PickerRoot(scope="server", path=str(r), name=None) for r in self.allowed_roots),
        ]

    async def list(self, scope: PickerScope, path: str | None = None, videos: bool = False) -> PickerListing:
        return await asyncio.to_thread(self._list, scope, path, videos)

    def _scope_roots(self, scope: PickerScope) -> tuple[Path, ...]:
        roots, missing = {
            "gallery": (self.libraries.roots, "There are no libraries yet."),
            "source": (self.settings.copy_source_roots, "Move jobs are disabled: no folders to move from are set in the settings."),
            "server": (self.allowed_roots, "No folders are allowed on this server."),
        }[scope]
        if not roots:
            raise InvalidJobRequestError(missing)
        return tuple(Path(os.path.normpath(r)) for r in roots)

    def _list(self, scope: PickerScope, path: str | None, videos: bool = False) -> PickerListing:
        roots = self._scope_roots(scope)
        if path and not os.path.isabs(path):
            raise PathOutsideRootError(f"Path must be absolute: {path}")
        # Lexical, not resolved: a symlink inside a root is followed even when it points elsewhere.
        target = Path(os.path.normpath(path)) if path else roots[0]
        # Outermost matching root, so you can always navigate back up to it.
        matching = [r for r in roots if target.is_relative_to(r)]
        if not matching:
            raise PathOutsideRootError(f"Not inside an allowed root: {path}")
        root = min(matching, key=lambda r: len(r.parts))
        if not target.is_dir():
            raise MediaFileNotFoundError(f"Folder not found: {path}")

        dirs: list[PickerDir] = []
        files: list[PickerFile] = []
        num_files = 0
        try:
            entries = list(os.scandir(target))
        except PermissionError as e:
            raise InvalidJobRequestError(f"The server can't read {target}") from e
        for entry in entries:
            if entry.is_dir():  # follows symlinks
                try:
                    dirs.append(self._describe(entry.name, target / entry.name, entry.is_symlink()))
                except OSError:
                    continue  # vanished meanwhile, or a mount that is private to another user or broken
            elif entry.is_file():
                num_files += 1
                if videos and os.path.splitext(entry.name)[1].lower() in VIDEO_SUFFIXES:
                    file = target / entry.name
                    files.append(PickerFile(name=entry.name, path=str(file), rel=self._rel(file), size=entry.stat().st_size))
        st = target.stat()
        return PickerListing(
            scope=scope,
            root=str(root),
            path=str(target),
            rel=self._rel(target),
            parent=None if target == root else str(target.parent),
            writable=os.access(target, os.W_OK | os.X_OK),
            owner=user_name(st.st_uid),
            num_files=num_files,
            dirs=sorted(dirs, key=lambda d: d.name.lower()),
            videos=sorted(files, key=lambda f: f.name.lower()),
        )

    def _describe(self, name: str, path: Path, is_symlink: bool) -> PickerDir:
        num_files, has_subdirs, readable = 0, False, True
        try:
            with os.scandir(path) as it:
                for entry in it:
                    if entry.is_dir():
                        has_subdirs = True
                    elif entry.is_file():
                        num_files += 1
                        if num_files >= MAX_FILE_COUNT:
                            break
        except OSError:
            readable = False
        return PickerDir(
            name=name,
            path=str(path),
            rel=self._rel(path),
            readable=readable,
            is_symlink=is_symlink,
            link_target=os.readlink(path) if is_symlink else None,
            writable=os.access(path, os.W_OK | os.X_OK),
            owner=user_name(path.stat().st_uid),
            num_files=num_files,
            more_files=num_files >= MAX_FILE_COUNT,
            has_subdirs=has_subdirs,
        )

    def _rel(self, path: Path) -> str | None:
        return self.libraries.rel(path) if self.libraries.find(path) is not None else None
