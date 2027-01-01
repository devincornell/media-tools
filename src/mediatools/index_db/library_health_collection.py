from __future__ import annotations

import dataclasses
import typing

from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from ..contracts.library_health import StorageHealthSnapshot


@dataclasses.dataclass(frozen=True)
class LibraryHealthCollection:
    _collection: AsyncCollection

    @classmethod
    def from_database(
        cls, database: AsyncDatabase, collection_name: str = "library_health_snapshots"
    ) -> typing.Self:
        return cls(database[collection_name])

    async def create_indexes(self) -> None:
        await self._collection.create_index([("created_at", -1), ("_id", 1)])

    async def insert(self, snapshot: StorageHealthSnapshot) -> None:
        document = snapshot.model_dump()
        document["_id"] = document.pop("id")
        await self._collection.insert_one(document)

    async def latest(self) -> StorageHealthSnapshot | None:
        document = await self._collection.find_one(sort=[("created_at", -1), ("_id", -1)])
        return self._record(document) if document is not None else None

    async def list(self, limit: int = 50, offset: int = 0) -> list[StorageHealthSnapshot]:
        cursor = self._collection.find({}).sort([("created_at", -1), ("_id", 1)]).skip(offset).limit(limit)
        return [self._record(document) async for document in cursor]

    @staticmethod
    def _record(document: dict[str, typing.Any]) -> StorageHealthSnapshot:
        fields = dict(document)
        fields["id"] = fields.pop("_id")
        return StorageHealthSnapshot.model_validate(fields)
