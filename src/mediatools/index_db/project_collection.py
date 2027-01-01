from __future__ import annotations

import dataclasses
import typing
from typing import Annotated

import pydantic
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from .playlist_collection import UtcDatetime


class ProjectRecord(pydantic.BaseModel):
    '''A video project. `doc` is a `contracts.editor.ProjectDoc`.'''

    model_config = pydantic.ConfigDict(populate_by_name=True, extra="ignore")

    id: Annotated[str, pydantic.Field(alias="_id")]
    name: str
    doc: dict[str, pydantic.JsonValue]
    revision: int = 1
    created_at: UtcDatetime
    updated_at: UtcDatetime


@dataclasses.dataclass(frozen=True)
class ProjectCollection:
    _collection: AsyncCollection

    @classmethod
    def from_database(cls, database: AsyncDatabase, collection_name: str = "video_projects") -> typing.Self:
        return cls(database[collection_name])

    async def list_all(self) -> list[ProjectRecord]:
        '''Every project, most recently changed first.'''
        cursor = self._collection.find({}).sort([("updated_at", -1), ("_id", 1)])
        return [ProjectRecord.model_validate(doc) async for doc in cursor]

    async def get(self, project_id: str) -> ProjectRecord | None:
        doc = await self._collection.find_one({"_id": project_id})
        return ProjectRecord.model_validate(doc) if doc else None

    async def insert(self, record: ProjectRecord) -> None:
        await self._collection.insert_one(record.model_dump(by_alias=True))

    async def replace(self, record: ProjectRecord, expected_revision: int) -> bool:
        '''Store `record` if the stored revision is still `expected_revision`; False if it changed meanwhile.'''
        result = await self._collection.replace_one(
            {"_id": record.id, "revision": expected_revision}, record.model_dump(by_alias=True),
        )
        return result.matched_count == 1

    async def delete(self, project_id: str) -> bool:
        result = await self._collection.delete_one({"_id": project_id})
        return result.deleted_count == 1
