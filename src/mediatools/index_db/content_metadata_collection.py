from __future__ import annotations

import dataclasses
import typing

from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from ..contracts.content_metadata import ContentMetadata


@dataclasses.dataclass(frozen=True)
class ContentMetadataCollection:
    _collection: AsyncCollection

    @classmethod
    def from_database(
        cls, database: AsyncDatabase, collection_name: str = "content_metadata"
    ) -> typing.Self:
        return cls(database[collection_name])

    async def create_indexes(self) -> None:
        await self._collection.create_index("tags")
        await self._collection.create_index([("watch_state", 1), ("updated_at", -1)])
        await self._collection.create_index([("rating", -1), ("updated_at", -1)])

    async def get(self, content_hash: str) -> ContentMetadata | None:
        document = await self._collection.find_one({"_id": content_hash})
        return self._record(document) if document is not None else None

    async def list(self, limit: int = 100, offset: int = 0) -> list[ContentMetadata]:
        cursor = self._collection.find({}).sort("_id", 1).skip(offset).limit(limit)
        return [self._record(document) async for document in cursor]

    async def count(self) -> int:
        return await self._collection.count_documents({})

    async def insert(self, record: ContentMetadata) -> bool:
        document = record.model_dump()
        document["_id"] = document.pop("content_hash")
        result = await self._collection.update_one(
            {"_id": record.content_hash},
            {"$setOnInsert": document},
            upsert=True,
        )
        return result.upserted_id is not None

    async def replace(self, record: ContentMetadata, expected_revision: int) -> bool:
        document = record.model_dump()
        document["_id"] = document.pop("content_hash")
        result = await self._collection.replace_one(
            {"_id": record.content_hash, "revision": expected_revision},
            document,
        )
        return result.matched_count == 1

    async def delete(self, content_hash: str) -> bool:
        return (await self._collection.delete_one({"_id": content_hash})).deleted_count == 1

    @staticmethod
    def _record(document: dict[str, typing.Any]) -> ContentMetadata:
        fields = dict(document)
        fields["content_hash"] = fields.pop("_id")
        return ContentMetadata.model_validate(fields)
