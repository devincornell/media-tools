from __future__ import annotations

import dataclasses
import datetime
import typing
import uuid
from collections.abc import Awaitable, Callable, Iterable

from ..contracts.gallery_history import (
    GalleryEntrySnapshot,
    GalleryHistoryItem,
    GalleryHistoryPage,
    GalleryHistoryRecord,
    GalleryRollbackResult,
)
from ..index_db import GalleryEntry
from .errors import GalleryConflictError, MediaFileNotFoundError
from .gallery_tree import GalleryTree


class GalleryHistoryStore(typing.Protocol):
    async def insert(self, record: GalleryHistoryRecord) -> None: ...
    async def get(self, history_id: str) -> GalleryHistoryRecord | None: ...
    async def list(self, limit: int = 100, offset: int = 0) -> list[GalleryHistoryRecord]: ...
    async def count(self) -> int: ...
    async def mark_rolled_back(
        self, history_id: str, rolled_back_at: datetime.datetime
    ) -> GalleryHistoryRecord | None: ...


Result = typing.TypeVar("Result")


def _utcnow() -> datetime.datetime:
    now = datetime.datetime.now(datetime.UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def gallery_snapshot(entries: Iterable[GalleryEntry]) -> list[GalleryEntrySnapshot]:
    return [
        GalleryEntrySnapshot.model_validate(entry.model_dump())
        for entry in sorted(entries, key=lambda entry: entry.id)
    ]


def gallery_entries(entries: Iterable[GalleryEntrySnapshot]) -> list[GalleryEntry]:
    return [GalleryEntry.model_validate(entry.model_dump()) for entry in entries]


@dataclasses.dataclass(frozen=True)
class GalleryHistoryService:
    tree: GalleryTree
    store: GalleryHistoryStore

    async def record(
        self,
        action: str,
        before: Iterable[GalleryEntry],
        after: Iterable[GalleryEntry],
        description: str = "",
        *,
        actor: str = "local",
        actor_id: str | None = None,
    ) -> GalleryHistoryRecord:
        before_snapshot = gallery_snapshot(before)
        after_snapshot = gallery_snapshot(after)
        record = GalleryHistoryRecord(
            id=uuid.uuid4().hex,
            action=action,
            description=description,
            before=before_snapshot,
            after=after_snapshot,
            created_at=_utcnow(),
            rolled_back_at=None,
            actor=actor,
            actor_id=actor_id,
            entry_count=len(after_snapshot),
        )
        await self.store.insert(record)
        return record

    async def record_change(
        self,
        action: str,
        change: Callable[[], Awaitable[Result]],
        description: str = "",
        *,
        actor: str = "local",
        actor_id: str | None = None,
    ) -> tuple[Result, GalleryHistoryRecord]:
        before = await self.tree.snapshot()
        result = await change()
        after = await self.tree.snapshot()
        record = await self.record(
            action, before, after, description, actor=actor, actor_id=actor_id,
        )
        return result, record

    async def history(self, limit: int = 100, offset: int = 0) -> GalleryHistoryPage:
        return GalleryHistoryPage(
            items=[
                self._summary(record)
                for record in await self.store.list(max(0, min(limit, 1_000)), max(0, offset))
            ],
            total=await self.store.count(),
        )

    async def get(self, history_id: str) -> GalleryHistoryRecord:
        record = await self.store.get(history_id)
        if record is None:
            raise MediaFileNotFoundError(f"Gallery history entry not found: {history_id}")
        return record

    async def rollback(self, history_id: str) -> GalleryRollbackResult:
        record = await self.get(history_id)
        if record.rolled_back_at is not None:
            raise GalleryConflictError("This gallery history entry has already been rolled back.")
        await self.tree.rollback_snapshot(gallery_entries(record.after), gallery_entries(record.before))
        rolled_back_at = _utcnow()
        updated = await self.store.mark_rolled_back(history_id, rolled_back_at)
        if updated is None:
            raise GalleryConflictError("The gallery history entry changed while it was being rolled back.")
        return GalleryRollbackResult(
            history=self._summary(updated), restored_entries=len(record.before)
        )

    @staticmethod
    def _summary(record: GalleryHistoryRecord) -> GalleryHistoryItem:
        return GalleryHistoryItem(
            id=record.id,
            action=record.action,
            description=record.description,
            entry_count=record.entry_count or len(record.after),
            created_at=record.created_at,
            rolled_back_at=record.rolled_back_at,
            actor=record.actor,
            actor_id=record.actor_id,
        )
