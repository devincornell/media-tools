'''Moves the files on disk to where they are in the gallery, and deletes removed ones if that was confirmed.'''
from __future__ import annotations

import asyncio
import collections
import errno
import logging
import os
import typing
from collections.abc import Iterable
from pathlib import Path

from ...constants import IMAGE_FILE_EXTENSIONS, VIDEO_FILE_EXTENSIONS
from ...contracts import ApplyLayoutRequest
from ...index_db import GalleryEntry, MediaDirIndexDoc
from ...jobs import JobContext
from ...mediadir import MediaDir
from ..disk_layout import (
    DiskLayoutService,
    Layout,
    PlannedMove,
    changed_since_scan,
    file_problem,
)
from . import fileops
from .handlers import Result, _Base, _capped, _span

logger = logging.getLogger(__name__)


class ApplyLayoutHandler(_Base):
    '''Each file is recorded as soon as it was moved, so stopping at any point leaves the gallery intact, and running
    again does the rest. Files are never overwritten.'''

    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        req = await self._load(job_id, ApplyLayoutRequest)
        await ctx.checkpoint(0, "Comparing the gallery with the disk", force=True)
        # Files can move between any two libraries.
        roots = [r.path for r in self.deps.libraries.items if r.path.is_dir()]
        async with self._locked(ctx, roots, exclusive=True):
            layout = await DiskLayoutService(self.deps.libraries, self.deps.tree).layout(
                req.library, req.delete_removed, job_id,
            )
            await self._run(job_id, req, layout, ctx)
        return None

    async def _run(self, job_id: str, req: ApplyLayoutRequest, layout: Layout, ctx: JobContext) -> None:
        deletions = layout.deletions if req.delete_removed else []
        ctx.log(f"{len(layout.moves)} file(s) to move, {len(deletions)} removed file(s) to delete, "
                f"{len(layout.problems)} to leave as they are")
        if req.confirm_deletions is not None and ctx.job.attempt_count <= 1 and len(deletions) < req.confirm_deletions:
            ctx.log(f"{req.confirm_deletions - len(deletions)} file(s) are kept, because they were restored or changed after the review")
        skipped = [f"{p.path}: {p.reason}" for p in layout.problems]
        for line in skipped:
            ctx.log(f"skipped: {line}")
        touched: set[Path] = set()
        moved = deleted = freed = 0
        finished = False
        gone: set[Path] = set()
        try:
            for i, entry in enumerate(deletions, 1):
                file = Path(typing.cast(str, entry.file))
                problem = await self.deps.tree.delete_removed_file(entry.id, job_id, self._unlink)
                if problem is None:
                    touched.add(file.parent)
                    deleted, freed = deleted + 1, freed + entry.size
                    ctx.log(f"deleted: {self._rel(file)}")
                else:
                    skipped.append(f"{self._rel(file)}: {problem}")
                    ctx.log(f"skipped: {skipped[-1]}")
                await ctx.checkpoint(_span(0, 10, i, len(deletions)), f"Deleting removed files {i}/{len(deletions)}")
            if req.delete_removed:
                await self.deps.tree.forget_empty_removals()

            total = sum(m.entry.size for m in layout.moves) or 1
            done = started = 0
            set_aside: dict[str, Path] = {}  # entry id -> where its file was
            for move, aside in _ordered(layout.moves):
                await ctx.checkpoint(10 + int(80 * done / total), f"Moving files {started}/{len(layout.moves)}")
                try:
                    if not await self._move(move, job_id, touched):
                        ctx.log(f"skipped, changed in the gallery meanwhile: {self._rel(move.source)}")
                    elif aside:
                        set_aside[move.entry.id] = move.source
                        ctx.log(f"set aside, trades places with another file: {self._rel(move.source)}")
                    else:
                        moved += 1
                        ctx.log(f"moved: {self._rel(set_aside.get(move.entry.id, move.source))} -> {self._rel(move.target)}")
                except OSError as e:
                    skipped.append(f"{move.entry.path}: {e.strerror or e}")
                    ctx.log(f"skipped: {skipped[-1]}")
                    if not aside and (before := set_aside.get(move.entry.id)) is not None:
                        await self._move(PlannedMove(move.entry, move.source, before), job_id, touched)
                if not aside:
                    started, done = started + 1, done + move.entry.size
            await ctx.checkpoint(90, "Updating folders", force=True)
            placed = await asyncio.to_thread(self._make_folders, layout.folders, ctx)
            await self.deps.tree.folders_applied({path: str(folder) for path, folder in placed.items()})
            finished = True
        finally:
            # Also when it was canceled or failed: the file index has to know what was done so far.
            if not finished:
                ctx.log("Stopped early. Files that were moved so far stay where they are now; apply again to do the rest.")
            keep = {Path(d) for e in await self.deps.tree.beneath(".", ["folder"]) for d in e.dirs}
            gone = await asyncio.to_thread(self._remove_empty, touched, keep)
            await self._refresh_index(touched | gone, ctx)

        if ctx.job.attempt_count > 1:
            # An earlier attempt may have been killed before it got to update the index.
            available = [r.path for r in self.deps.libraries.items if r.path.is_dir()]
            await self._reindex_all(available, ctx, 91, 100)
        warnings = [f"{len(skipped)} file(s) were left as they are (see `skipped` in the result)."] if skipped else []
        ctx.log(f"Moved {moved} and deleted {deleted} file(s), removed {len(gone)} empty folder(s), skipped {len(skipped)}")
        result: Result = {
            "moved": moved,
            "deleted": deleted,
            "deleted_bytes": freed,
            "folders_removed": len(gone),
            "skipped": _capped(skipped),
            "skipped_count": len(skipped),
            "warnings": _capped(warnings),
        }
        await self.deps.records.set_result(job_id, result)

    def _unlink(self, entry: GalleryEntry) -> str | None:
        '''Delete the file of a removed item unless anything about it changed; returns why it was kept.'''
        if problem := file_problem(self.deps.libraries, entry):
            return problem
        if changed_since_scan(entry):
            return "It was changed since the last scan."
        try:
            os.unlink(typing.cast(str, entry.file))
        except OSError as e:
            return e.strerror or str(e)
        return None

    async def _move(self, move: PlannedMove, job_id: str, touched: set[Path]) -> bool:
        '''Move one file; False if the user has moved or removed the item since the plan was made.'''
        entry = await self.deps.tree.store.get(move.entry.id)
        if entry is None or not entry.visible or entry.path != move.entry.path or entry.file != str(move.source):
            return False

        def place() -> None:
            move.target.parent.mkdir(parents=True, exist_ok=True)
            if not fileops.place_file(move.source, move.target, job_id[:8]):
                raise FileExistsError(errno.EEXIST, "Something else has this path on disk")

        touched.update((move.source.parent, move.target.parent))
        await asyncio.to_thread(place)
        await self.deps.tree.file_moved(entry.id, str(move.source), str(move.target))
        return True

    def _make_folders(self, folders: dict[str, Path], ctx: JobContext) -> dict[str, Path]:
        made = {}
        for path, folder in folders.items():
            try:
                folder.mkdir(parents=True, exist_ok=True)
                made[path] = folder
            except OSError as e:
                ctx.log(f"Can't make {self._display(folder)}: {e.strerror or e}")
        return made

    def _remove_empty(self, touched: Iterable[Path], keep: set[Path]) -> set[Path]:
        '''Remove folders that this job has emptied, unless they are gallery folders.'''
        gone: set[Path] = set()
        for folder in sorted(touched, key=lambda p: len(p.parts), reverse=True):
            while not self.deps.libraries.is_root(folder) and folder not in keep:
                try:
                    os.rmdir(folder)
                except FileNotFoundError:
                    pass
                except OSError:
                    break  # something is left in it
                gone.add(folder)
                folder = folder.parent
        return gone

    async def _refresh_index(self, folders: Iterable[Path], ctx: JobContext) -> None:
        '''Index exactly these folders and the ones above them, without going through whole libraries.'''
        dirs = self.deps.index.dirs
        affected = {p for f in folders for p in (f, *f.parents) if self.deps.libraries.find(p) is not None}
        for folder in sorted(affected, key=lambda p: len(p.parts), reverse=True):
            children = {d.path.name for d in await dirs.find_direct_subdirs(folder)}
            try:
                doc = await asyncio.to_thread(_scan_folder, folder, children)
            except Exception as e:
                logger.warning("Could not index %s", folder, exc_info=True)
                ctx.log(f"Could not index {self._display(folder)} ({type(e).__name__}: {e}); rescan it later")
                continue
            if doc is None and not self.deps.libraries.is_root(folder):
                await dirs.delete_by_path_prefix(folder)
            elif doc is not None:
                await dirs.upsert_directory(doc)


def _scan_folder(folder: Path, indexed_subfolders: set[str]) -> MediaDirIndexDoc | None:
    '''Index one folder without its subfolders; None if there is nothing in it, like in a full scan.'''
    if not folder.is_dir():
        return None
    with os.scandir(folder) as entries:
        content: dict[str, dict | None] = {}
        for entry in entries:
            if entry.is_file():
                content[entry.name] = None
            elif entry.is_dir() and entry.name in indexed_subfolders:
                content[entry.name] = {}
    if not content:
        return None
    return MediaDirIndexDoc.from_media_dir_scan(
        MediaDir.from_file_tree(content, folder, VIDEO_FILE_EXTENSIONS, IMAGE_FILE_EXTENSIONS)
    )


def _ordered(moves: list[PlannedMove]) -> typing.Iterator[tuple[PlannedMove, bool]]:
    '''The moves in an order in which each target is free. Files that trade places need an extra step, marked with True,
    which sets one of them aside.'''
    waiting = {m.source: m for m in moves}
    blocked = {m.target: m for m in moves if m.target in waiting}
    ready = collections.deque(m for m in moves if m.target not in waiting)
    while waiting:
        if ready:
            move = ready.popleft()
            yield move, False
        else:
            # Only cycles are left. This opens one up; the file moves to its target once that is free.
            move = next(iter(waiting.values()))
            aside = move.source.with_name(f".{move.entry.id[:8]}.moving{move.source.suffix}")
            yield PlannedMove(move.entry, move.source, aside), True
            waiting[aside] = blocked[move.target] = PlannedMove(move.entry, aside, move.target)
        del waiting[move.source]
        if (unblocked := blocked.pop(move.source, None)) is not None:
            ready.append(unblocked)
