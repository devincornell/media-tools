from __future__ import annotations

import dataclasses
import datetime
import typing

from ..contracts.content_metadata import (
    ContentMetadata,
    ContentMetadataPage,
    ContentMetadataUpdate,
    ContentWatchUpdate,
)
from .errors import GalleryConflictError


class ContentMetadataStore(typing.Protocol):
    async def get(self, content_hash: str) -> ContentMetadata | None: ...
    async def list(self, limit: int = 100, offset: int = 0) -> list[ContentMetadata]: ...
    async def count(self) -> int: ...
    async def insert(self, record: ContentMetadata) -> bool: ...
    async def replace(self, record: ContentMetadata, expected_revision: int) -> bool: ...
    async def delete(self, content_hash: str) -> bool: ...


def _now() -> datetime.datetime:
    now = datetime.datetime.now(datetime.UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _tags(values: list[str]) -> list[str]:
    found: dict[str, str] = {}
    for value in values:
        tag = value.strip()
        key = tag.casefold()
        if tag and key not in found:
            found[key] = tag
    return list(found.values())


@dataclasses.dataclass(frozen=True)
class ContentMetadataService:
    store: ContentMetadataStore

    async def get(self, content_hash: str) -> ContentMetadata:
        key = self._hash(content_hash)
        record = await self.store.get(key)
        return record if record is not None else self._empty(key)

    async def list(self, limit: int = 100, offset: int = 0) -> ContentMetadataPage:
        return ContentMetadataPage(
            items=await self.store.list(max(0, min(limit, 1_000)), max(0, offset)),
            total=await self.store.count(),
        )

    async def update(
        self,
        content_hash: str,
        change: ContentMetadataUpdate,
        expected_revision: int | None = None,
    ) -> ContentMetadata:
        key = self._hash(content_hash)
        if expected_revision is not None and expected_revision < 1:
            raise GalleryConflictError("expected_revision must be at least 1.")
        for attempt in range(3):
            current = await self.store.get(key)
            if expected_revision is not None and current is not None and current.revision != expected_revision:
                raise GalleryConflictError("The content metadata changed; reload it before saving.")
            record = current or self._empty(key)
            values: dict[str, typing.Any] = {}
            for field in change.model_fields_set:
                value = getattr(change, field)
                if value is None and field not in {"rating", "last_watched_at"}:
                    continue
                if field == "tags" and value is not None:
                    value = _tags(value)
                if field == "chapters" and value is not None:
                    value = sorted(value, key=lambda chapter: chapter.start_seconds)
                values[field] = value
            now = _now()
            updated = record.model_copy(update={
                **values,
                "revision": record.revision + 1 if current is not None else 1,
                "created_at": record.created_at if current is not None else now,
                "updated_at": now,
            })
            saved = (
                await self.store.replace(updated, current.revision)
                if current is not None
                else await self.store.insert(updated)
            )
            if saved:
                return ContentMetadata.model_validate(updated)
            if expected_revision is not None or attempt == 2:
                raise GalleryConflictError("The content metadata changed; reload it before saving.")
        raise AssertionError("unreachable")

    async def update_watch(
        self, content_hash: str, change: ContentWatchUpdate
    ) -> ContentMetadata:
        key = self._hash(content_hash)
        stored = await self.store.get(key)
        current = stored or self._empty(key)
        update = ContentMetadataUpdate(
            resume_position_seconds=change.resume_position_seconds,
            watch_state=change.watch_state,
            watch_count=current.watch_count + (1 if change.completed else 0),
            last_watched_at=change.watched_at or _now(),
        )
        return await self.update(key, update, stored.revision if stored is not None else None)

    async def delete(self, content_hash: str) -> bool:
        return await self.store.delete(self._hash(content_hash))

    @staticmethod
    def _hash(content_hash: str) -> str:
        value = content_hash.strip()
        if not value:
            raise ValueError("content_hash cannot be empty")
        return value

    @staticmethod
    def _empty(content_hash: str) -> ContentMetadata:
        now = _now()
        return ContentMetadata(
            content_hash=content_hash,
            notes="",
            rating=None,
            tags=[],
            custom_fields={},
            chapters=[],
            resume_position_seconds=0.0,
            watch_state="unwatched",
            watch_count=0,
            last_watched_at=None,
            revision=1,
            created_at=now,
            updated_at=now,
        )
