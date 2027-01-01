from __future__ import annotations

import asyncio
import dataclasses
import os
import shutil
import typing
import uuid
from datetime import UTC, datetime

from ..contracts.gallery_issues import GalleryIssue, GalleryIssueKind
from ..contracts.library_health import (
    HealthDashboard,
    LibraryHealth,
    StorageHealthSnapshot,
)
from ..index_db import GalleryEntry
from .gallery_tree import GalleryTree


class LibraryHealthStore(typing.Protocol):
    async def insert(self, snapshot: StorageHealthSnapshot) -> None: ...
    async def latest(self) -> StorageHealthSnapshot | None: ...
    async def list(self, limit: int = 50, offset: int = 0) -> list[StorageHealthSnapshot]: ...


class HealthIssueReader(typing.Protocol):
    async def list(
        self, state: typing.Literal["active", "ignored", "resolved"] | None = None,
        limit: int = 500, offset: int = 0,
    ) -> list[GalleryIssue]: ...


class HealthMetadataReader(typing.Protocol):
    async def count(self) -> int: ...


def _now() -> datetime:
    now = datetime.now(UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


@dataclasses.dataclass(frozen=True)
class LibraryHealthService:
    tree: GalleryTree
    store: LibraryHealthStore
    issues: HealthIssueReader | None = None
    metadata: HealthMetadataReader | None = None

    async def capture(self) -> StorageHealthSnapshot:
        entries = await self.tree.store.everything()
        active = await self.issues.list("active", 10_000) if self.issues is not None else []
        snapshot = await asyncio.to_thread(self._snapshot, entries, active)
        await self.store.insert(snapshot)
        return snapshot

    async def latest(self) -> StorageHealthSnapshot | None:
        return await self.store.latest()

    async def history(self, limit: int = 50, offset: int = 0) -> list[StorageHealthSnapshot]:
        return await self.store.list(max(0, min(limit, 1_000)), max(0, offset))

    async def dashboard(self, refresh: bool = False) -> HealthDashboard:
        snapshot = await self.capture() if refresh else await self.latest()
        if snapshot is None:
            snapshot = await self.capture()
        active = await self.issues.list("active", 10_000) if self.issues is not None else []
        ignored = await self.issues.list("ignored", 10_000) if self.issues is not None else []
        issue_counts: dict[GalleryIssueKind, int] = {
            kind: sum(issue.kind == kind for issue in active)
            for kind in ("missing", "unavailable", "duplicate", "symlink", "unindexed")
        }
        return HealthDashboard(
            snapshot=snapshot,
            active_issues=len(active),
            ignored_issues=len(ignored),
            duplicate_groups=issue_counts["duplicate"],
            issue_counts=issue_counts,
            metadata_entries=await self.metadata.count() if self.metadata is not None else 0,
        )

    def _snapshot(
        self, entries: list[GalleryEntry], active: list[GalleryIssue]
    ) -> StorageHealthSnapshot:
        issues_by_library: dict[str, int] = {}
        for issue in active:
            for name in {path.partition("/")[0] for path in issue.paths}:
                issues_by_library[name] = issues_by_library.get(name, 0) + 1

        libraries: list[LibraryHealth] = []
        device_usage: dict[int, tuple[int, int, int]] = {}
        for library in self.tree.libraries.items:
            root = library.path
            available = root.is_dir()
            usage = None
            if available:
                try:
                    usage = shutil.disk_usage(root)
                    device = os.stat(root).st_dev
                    device_usage.setdefault(device, (usage.total, usage.used, usage.free))
                except OSError:
                    available = False
            members = [entry for entry in entries if entry.path.partition("/")[0] == library.name]
            files = [entry for entry in members if entry.file is not None]
            libraries.append(LibraryHealth(
                name=library.name,
                path=str(root),
                available=available,
                total_bytes=usage.total if usage is not None else None,
                used_bytes=usage.used if usage is not None else None,
                free_bytes=usage.free if usage is not None else None,
                entry_count=len(members),
                file_count=len(files),
                video_count=sum(entry.kind == "video" for entry in files),
                image_count=sum(entry.kind == "image" for entry in files),
                folder_count=sum(entry.is_folder for entry in members),
                missing_count=sum(
                    entry.missing_since is not None
                    or (entry.file is not None and not os.path.lexists(entry.file))
                    for entry in members
                ),
                removed_count=sum(entry.removed_at is not None for entry in members),
                indexed_bytes=sum(entry.size for entry in files),
                active_issue_count=issues_by_library.get(library.name, 0),
            ))
        totals = tuple(map(sum, zip(*device_usage.values()))) if device_usage else None
        files = [entry for entry in entries if entry.file is not None]
        return StorageHealthSnapshot(
            id=uuid.uuid4().hex,
            created_at=_now(),
            available_libraries=sum(library.available for library in libraries),
            library_count=len(libraries),
            total_bytes=totals[0] if totals is not None else None,
            used_bytes=totals[1] if totals is not None else None,
            free_bytes=totals[2] if totals is not None else None,
            entry_count=len(entries),
            file_count=len(files),
            missing_count=sum(
                entry.missing_since is not None
                or (entry.file is not None and not os.path.lexists(entry.file))
                for entry in entries
            ),
            removed_count=sum(entry.removed_at is not None for entry in entries),
            indexed_bytes=sum(entry.size for entry in files),
            libraries=libraries,
        )
