from __future__ import annotations

import dataclasses
import datetime
import typing
from collections.abc import Sequence

from pymongo import ReturnDocument
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from ..contracts.gallery_issues import GalleryIssue, GalleryIssueState


@dataclasses.dataclass(frozen=True)
class GalleryIssueCollection:
    _collection: AsyncCollection

    @classmethod
    def from_database(
        cls, database: AsyncDatabase, collection_name: str = "gallery_issues"
    ) -> typing.Self:
        return cls(database[collection_name])

    async def create_indexes(self) -> None:
        await self._collection.create_index([("state", 1), ("updated_at", -1)])
        await self._collection.create_index("kind")
        await self._collection.create_index("entry_ids")

    async def get(self, issue_id: str) -> GalleryIssue | None:
        document = await self._collection.find_one({"_id": issue_id})
        return self._record(document) if document is not None else None

    async def list(
        self, state: GalleryIssueState | None = None, limit: int = 500, offset: int = 0
    ) -> list[GalleryIssue]:
        query = {"state": state} if state is not None else {}
        cursor = self._collection.find(query).sort([("updated_at", -1), ("_id", 1)]).skip(offset).limit(limit)
        return [self._record(document) async for document in cursor]

    async def count(self, state: GalleryIssueState | None = None) -> int:
        return await self._collection.count_documents({"state": state} if state is not None else {})

    async def sync(self, issues: Sequence[GalleryIssue], scanned_at: datetime.datetime) -> int:
        """Persist present issues while preserving intentional ignores and first-seen timestamps."""
        present = set()
        for issue in issues:
            present.add(issue.id)
            document = issue.model_dump()
            document["_id"] = document.pop("id")
            first_seen = document.pop("first_seen_at")
            update: list[dict[str, typing.Any]] = [
                {
                    "$set": {
                        **document,
                        "state": {
                            "$cond": [{"$eq": ["$state", "ignored"]}, "ignored", "active"]
                        },
                        "first_seen_at": {"$ifNull": ["$first_seen_at", first_seen]},
                        "resolved_at": None,
                        "resolution": None,
                        "updated_at": scanned_at,
                    }
                }
            ]
            await self._collection.update_one({"_id": issue.id}, update, upsert=True)
        query: dict[str, typing.Any] = {"state": {"$ne": "resolved"}}
        if present:
            query["_id"] = {"$nin": list(present)}
        result = await self._collection.update_many(
            query,
            {
                "$set": {
                    "state": "resolved",
                    "resolved_at": scanned_at,
                    "updated_at": scanned_at,
                    "resolution": "Issue no longer appears in the gallery tree.",
                }
            },
        )
        return result.modified_count

    async def ignore(
        self, issue_id: str, ignored_at: datetime.datetime
    ) -> GalleryIssue | None:
        document = await self._collection.find_one_and_update(
            {"_id": issue_id, "state": {"$ne": "resolved"}},
            {"$set": {"state": "ignored", "resolution": None, "updated_at": ignored_at}},
            return_document=ReturnDocument.AFTER,
        )
        return self._record(document) if document is not None else None

    async def resolve(
        self, issue_id: str, resolution: str, resolved_at: datetime.datetime
    ) -> GalleryIssue | None:
        document = await self._collection.find_one_and_update(
            {"_id": issue_id, "state": {"$ne": "resolved"}},
            {
                "$set": {
                    "state": "resolved",
                    "resolution": resolution,
                    "resolved_at": resolved_at,
                    "updated_at": resolved_at,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return self._record(document) if document is not None else None

    @staticmethod
    def _record(document: dict[str, typing.Any]) -> GalleryIssue:
        fields = dict(document)
        fields["id"] = fields.pop("_id")
        return GalleryIssue.model_validate(fields)
