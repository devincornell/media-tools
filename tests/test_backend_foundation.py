from __future__ import annotations

import asyncio
import builtins
import datetime
from pathlib import Path

import pytest

from mediatools.application import (
    ContentMetadataService,
    GalleryHistoryService,
    GalleryIssueService,
    LibraryHealthService,
)
from mediatools.application.errors import GalleryConflictError
from mediatools.application.gallery_tree import GalleryTree
from mediatools.application.libraries import Libraries
from mediatools.contracts import (
    ContentMetadata,
    ContentMetadataUpdate,
    ContentWatchUpdate,
    GalleryHistoryRecord,
    GalleryIssue,
    MediaChapter,
    StorageHealthSnapshot,
)
from mediatools.index_db import GalleryEntry, GalleryHistoryCollection
from tests.tree_store import MemoryTree, NoFavorites, ScannedDocs


class HistoryMemory:
    def __init__(self) -> None:
        self.records: dict[str, GalleryHistoryRecord] = {}

    async def insert(self, record: GalleryHistoryRecord) -> None:
        self.records[record.id] = record

    async def get(self, history_id: str) -> GalleryHistoryRecord | None:
        return self.records.get(history_id)

    async def list(self, limit: int = 100, offset: int = 0) -> list[GalleryHistoryRecord]:
        return sorted(self.records.values(), key=lambda item: item.created_at, reverse=True)[offset:offset + limit]

    async def count(self) -> int:
        return len(self.records)

    async def mark_rolled_back(
        self, history_id: str, rolled_back_at: datetime.datetime
    ) -> GalleryHistoryRecord | None:
        record = self.records.get(history_id)
        if record is None or record.rolled_back_at is not None:
            return None
        updated = record.model_copy(update={"rolled_back_at": rolled_back_at})
        self.records[history_id] = updated
        return updated


class IssueMemory:
    def __init__(self) -> None:
        self.records: dict[str, GalleryIssue] = {}

    async def get(self, issue_id: str) -> GalleryIssue | None:
        return self.records.get(issue_id)

    async def list(self, state=None, limit: int = 500, offset: int = 0) -> builtins.list[GalleryIssue]:
        values = [issue for issue in self.records.values() if state is None or issue.state == state]
        return sorted(values, key=lambda issue: issue.id)[offset:offset + limit]

    async def count(self, state=None) -> int:
        return sum(state is None or issue.state == state for issue in self.records.values())

    async def sync(self, issues: list[GalleryIssue], scanned_at: datetime.datetime) -> int:
        present = {issue.id for issue in issues}
        resolved = 0
        for issue in issues:
            old = self.records.get(issue.id)
            self.records[issue.id] = issue.model_copy(update={
                "state": "ignored" if old is not None and old.state == "ignored" else "active",
                "first_seen_at": old.first_seen_at if old else issue.first_seen_at,
                "updated_at": scanned_at,
            })
        for issue in list(self.records.values()):
            if issue.id not in present and issue.state != "resolved":
                self.records[issue.id] = issue.model_copy(update={
                    "state": "resolved",
                    "resolved_at": scanned_at,
                    "updated_at": scanned_at,
                    "resolution": "Issue no longer appears in the gallery tree.",
                })
                resolved += 1
        return resolved

    async def ignore(self, issue_id: str, ignored_at: datetime.datetime) -> GalleryIssue | None:
        issue = self.records.get(issue_id)
        if issue is None or issue.state == "resolved":
            return None
        updated = issue.model_copy(update={"state": "ignored", "updated_at": ignored_at})
        self.records[issue_id] = updated
        return updated

    async def resolve(
        self, issue_id: str, resolution: str, resolved_at: datetime.datetime
    ) -> GalleryIssue | None:
        issue = self.records.get(issue_id)
        if issue is None or issue.state == "resolved":
            return None
        updated = issue.model_copy(update={
            "state": "resolved",
            "resolution": resolution,
            "resolved_at": resolved_at,
            "updated_at": resolved_at,
        })
        self.records[issue_id] = updated
        return updated


class HealthMemory:
    def __init__(self) -> None:
        self.snapshots: list[StorageHealthSnapshot] = []

    async def insert(self, snapshot: StorageHealthSnapshot) -> None:
        self.snapshots.append(snapshot)

    async def latest(self) -> StorageHealthSnapshot | None:
        return self.snapshots[-1] if self.snapshots else None

    async def list(self, limit: int = 50, offset: int = 0) -> list[StorageHealthSnapshot]:
        return list(reversed(self.snapshots))[offset:offset + limit]


class MetadataMemory:
    def __init__(self) -> None:
        self.records: dict[str, ContentMetadata] = {}

    async def get(self, content_hash: str) -> ContentMetadata | None:
        return self.records.get(content_hash)

    async def list(self, limit: int = 100, offset: int = 0) -> list[ContentMetadata]:
        return sorted(self.records.values(), key=lambda record: record.content_hash)[offset:offset + limit]

    async def count(self) -> int:
        return len(self.records)

    async def insert(self, record: ContentMetadata) -> bool:
        if record.content_hash in self.records:
            return False
        self.records[record.content_hash] = record
        return True

    async def replace(self, record: ContentMetadata, expected_revision: int) -> bool:
        current = self.records.get(record.content_hash)
        if current is None or current.revision != expected_revision:
            return False
        self.records[record.content_hash] = record
        return True

    async def delete(self, content_hash: str) -> bool:
        return self.records.pop(content_hash, None) is not None


def _tree(tmp_path: Path) -> tuple[GalleryTree, MemoryTree, Path]:
    root = tmp_path / "movies"
    root.mkdir()
    store = MemoryTree()
    tree = GalleryTree(
        libraries=Libraries.of(Movies=root),
        store=store,
        dirs=ScannedDocs([]),
        favorites=NoFavorites(),
    )
    return tree, store, root


def test_history_exact_snapshot_rollback_and_conflict(tmp_path: Path) -> None:
    async def body() -> None:
        tree, store, root = _tree(tmp_path)
        file = root / "a.mp4"
        file.write_bytes(b"a")
        await store.write([GalleryEntry(
            kind="video", path="Movies/a.mp4", file=str(file), hash="hash-a", size=1, mtime=1,
        )])
        history = GalleryHistoryService(tree, HistoryMemory())

        async def rename() -> None:
            await tree.rename("Movies/a.mp4", "b.mp4")

        _, event = await history.record_change("rename", rename)
        assert event.before[0].path == "Movies/a.mp4"
        assert event.after[0].path == "Movies/b.mp4"
        page = await history.history()
        assert page.items[0].entry_count == 1
        assert not hasattr(page.items[0], "before")
        rolled = await history.rollback(event.id)
        assert rolled.restored_entries == 1
        assert (await tree.snapshot())[0].path == "Movies/a.mp4"
        assert file.exists()

        async def rename_again() -> None:
            await tree.rename("Movies/a.mp4", "b.mp4")

        _, stale = await history.record_change("rename", rename_again)
        await tree.rename("Movies/b.mp4", "c.mp4")
        with pytest.raises(GalleryConflictError):
            await history.rollback(stale.id)

    asyncio.run(body())


def test_history_snapshots_are_chunked_below_mongo_document_limit() -> None:
    entries = [{"id": str(index)} for index in range(1_251)]
    chunks = GalleryHistoryCollection._chunks("history", "before", entries)
    assert [len(chunk["entries"]) for chunk in chunks] == [500, 500, 251]
    assert [chunk["part"] for chunk in chunks] == [0, 1, 2]


def test_conflict_scan_ignore_and_duplicate_resolution_preserves_disk(tmp_path: Path) -> None:
    async def body() -> None:
        tree, store, root = _tree(tmp_path)
        a, b = root / "a.mp4", root / "b.mp4"
        a.write_bytes(b"a")
        b.write_bytes(b"b")
        link = root / "linked.mp4"
        link.symlink_to(a)
        (root / "new.txt").write_text("not indexed yet")
        entries = [
            GalleryEntry(kind="video", path="Movies/a.mp4", file=str(a), hash="same", size=1, mtime=1),
            GalleryEntry(kind="video", path="Movies/b.mp4", file=str(b), hash="same", size=1, mtime=1),
            GalleryEntry(
                kind="video", path="Movies/missing.mp4", file=str(root / "missing.mp4"),
                hash="missing", missing_since=datetime.datetime.now(datetime.UTC),
            ),
            GalleryEntry(kind="video", path="Movies/linked.mp4", file=str(link), hash="linked"),
        ]
        await store.write(entries)
        issue_store = IssueMemory()
        service = GalleryIssueService(tree, issue_store)

        scan = await service.scan()
        assert {issue.kind for issue in scan.issues} == {
            "duplicate", "missing", "symlink", "unindexed",
        }
        missing = next(issue for issue in scan.issues if issue.kind == "missing")
        assert (await service.ignore(missing.id)).state == "ignored"
        assert (await service.scan()).ignored == 1

        duplicate = next(issue for issue in scan.issues if issue.kind == "duplicate")
        keep = duplicate.entry_ids[0]
        resolved = await service.resolve_duplicate(duplicate.id, keep)
        assert len(resolved.removed_entry_ids) == 1
        assert a.exists() and b.exists()
        assert sum(entry.visible for entry in await store.everything()) == 2

    asyncio.run(body())


def test_health_snapshot_and_metadata_updates(tmp_path: Path) -> None:
    async def body() -> None:
        tree, store, root = _tree(tmp_path)
        file = root / "a.mp4"
        file.write_bytes(b"abc")
        await store.write([GalleryEntry(
            kind="video", path="Movies/a.mp4", file=str(file), hash="content", size=3, mtime=1,
        )])
        issues = IssueMemory()
        metadata_store = MetadataMemory()
        metadata = ContentMetadataService(metadata_store)
        changed = await metadata.update(
            "content",
            ContentMetadataUpdate(
                notes="keep",
                rating=4,
                tags=["Favorite", "favorite"],
                custom_fields={"source": "phone"},
                chapters=[MediaChapter(title="Intro", start_seconds=0, end_seconds=4)],
            ),
        )
        assert changed.revision == 1
        assert changed.tags == ["Favorite"]

        watching = await metadata.update_watch(
            "content",
            ContentWatchUpdate(
                resume_position_seconds=12.5,
                watch_state="watched",
                completed=True,
            ),
        )
        assert watching.watch_count == 1
        assert watching.resume_position_seconds == 12.5

        health_store = HealthMemory()
        health = LibraryHealthService(tree, health_store, issues, metadata_store)
        snapshot = await health.capture()
        assert snapshot.file_count == 1 and snapshot.indexed_bytes == 3
        dashboard = await health.dashboard()
        assert dashboard.metadata_entries == 1
        assert dashboard.snapshot.id == snapshot.id

    asyncio.run(body())
