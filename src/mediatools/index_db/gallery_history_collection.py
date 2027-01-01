from __future__ import annotations

import builtins
import dataclasses
import datetime
import typing
import uuid

from pymongo import ReturnDocument
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from ..contracts.gallery_history import GalleryHistoryRecord


@dataclasses.dataclass(frozen=True)
class GalleryHistoryCollection:
    _collection: AsyncCollection
    _snapshots: AsyncCollection

    @classmethod
    def from_database(
        cls, database: AsyncDatabase, collection_name: str = "gallery_history"
    ) -> typing.Self:
        return cls(database[collection_name], database[f"{collection_name}_snapshots"])

    async def create_indexes(self) -> None:
        await self._collection.create_index([("created_at", -1), ("_id", 1)])
        await self._collection.create_index("rolled_back_at")
        await self._snapshots.create_index([("history_id", 1), ("side", 1), ("part", 1)], unique=True)
        await self._snapshots.create_index("history_id")

    async def insert(self, record: GalleryHistoryRecord) -> None:
        document = record.model_dump()
        document["_id"] = document.pop("id")
        before, after = document.pop("before"), document.pop("after")
        document["entry_count"] = len(after)
        chunks = self._chunks(record.id, "before", before) + self._chunks(record.id, "after", after)
        inserted = False
        try:
            if chunks:
                await self._snapshots.insert_many(chunks)
            await self._collection.insert_one(document)
            inserted = True
        finally:
            if not inserted:
                await self._snapshots.delete_many({"history_id": record.id})

    async def get(self, history_id: str) -> GalleryHistoryRecord | None:
        document = await self._collection.find_one({"_id": history_id})
        if document is None:
            return None
        before = await self._snapshot(history_id, "before")
        after = await self._snapshot(history_id, "after")
        return self._record(document, before, after, hydrate=True)

    async def list(self, limit: int = 100, offset: int = 0) -> builtins.list[GalleryHistoryRecord]:
        cursor = self._collection.find({}).sort([("created_at", -1), ("_id", 1)]).skip(offset).limit(limit)
        return [self._record(document, [], [], hydrate=False) async for document in cursor]

    async def count(self) -> int:
        return await self._collection.count_documents({})

    async def mark_rolled_back(
        self, history_id: str, rolled_back_at: datetime.datetime
    ) -> GalleryHistoryRecord | None:
        document = await self._collection.find_one_and_update(
            {"_id": history_id, "rolled_back_at": None},
            {"$set": {"rolled_back_at": rolled_back_at}},
            return_document=ReturnDocument.AFTER,
        )
        if document is None:
            return None
        return self._record(
            document,
            await self._snapshot(history_id, "before"),
            await self._snapshot(history_id, "after"),
            hydrate=True,
        )

    @staticmethod
    def _record(
        document: dict[str, typing.Any],
        before: builtins.list[dict[str, typing.Any]],
        after: builtins.list[dict[str, typing.Any]],
        *,
        hydrate: bool,
    ) -> GalleryHistoryRecord:
        fields = dict(document)
        fields["id"] = fields.pop("_id")
        embedded_before = fields.pop("before", [])
        embedded_after = fields.pop("after", [])
        fields["entry_count"] = fields.get("entry_count", len(embedded_after))
        fields["before"] = (before or embedded_before) if hydrate else []
        fields["after"] = (after or embedded_after) if hydrate else []
        return GalleryHistoryRecord.model_validate(fields)

    async def _snapshot(
        self, history_id: str, side: str,
    ) -> builtins.list[dict[str, typing.Any]]:
        cursor = self._snapshots.find(
            {"history_id": history_id, "side": side}
        ).sort("part", 1)
        return [entry async for chunk in cursor for entry in chunk["entries"]]

    @staticmethod
    def _chunks(
        history_id: str, side: str, entries: builtins.list[dict[str, typing.Any]],
    ) -> builtins.list[dict[str, typing.Any]]:
        return [
            {
                "_id": uuid.uuid4().hex,
                "history_id": history_id,
                "side": side,
                "part": part,
                "entries": entries[start:start + 500],
            }
            for part, start in enumerate(range(0, len(entries), 500))
        ]
