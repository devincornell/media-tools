from __future__ import annotations

import dataclasses
import datetime
import typing
from typing import Annotated

import pydantic
import pymongo.errors
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase


def _as_utc(value: datetime.datetime) -> datetime.datetime:
    return value.replace(tzinfo=datetime.UTC) if value.tzinfo is None else value


UtcDatetime = Annotated[datetime.datetime, pydantic.AfterValidator(_as_utc)]


class PlaylistItemRecord(pydantic.BaseModel):
    '''A video in a playlist. The hash identifies it; the gallery path is where it was last seen.'''

    hash: str
    path: str
    added_at: UtcDatetime


class PlaylistRecord(pydantic.BaseModel):
    '''A playlist. `items` is in playback order and has each hash at most once.'''

    model_config = pydantic.ConfigDict(populate_by_name=True, extra="ignore")

    id: Annotated[str, pydantic.Field(alias="_id")]
    name: str
    name_key: str
    description: str = ""
    items: list[PlaylistItemRecord] = []
    revision: int = 1
    created_at: UtcDatetime
    updated_at: UtcDatetime


class PlaylistNameTakenError(Exception):
    '''Another playlist already has this name.'''


@dataclasses.dataclass(frozen=True)
class PlaylistCollection:
    _collection: AsyncCollection

    @classmethod
    def from_database(cls, database: AsyncDatabase, collection_name: str = "playlists") -> typing.Self:
        return cls(database[collection_name])

    async def create_indexes(self) -> None:
        await self._collection.create_index("name_key", unique=True)

    async def list_all(self) -> list[PlaylistRecord]:
        '''Every playlist, most recently changed first.'''
        cursor = self._collection.find({}).sort([("updated_at", -1), ("_id", 1)])
        return [PlaylistRecord.model_validate(doc) async for doc in cursor]

    async def get(self, playlist_id: str) -> PlaylistRecord | None:
        doc = await self._collection.find_one({"_id": playlist_id})
        return PlaylistRecord.model_validate(doc) if doc else None

    async def insert(self, record: PlaylistRecord) -> None:
        try:
            await self._collection.insert_one(record.model_dump(by_alias=True))
        except pymongo.errors.DuplicateKeyError as e:
            raise PlaylistNameTakenError(record.name) from e

    async def replace(self, record: PlaylistRecord, expected_revision: int) -> bool:
        '''Store `record` if the stored revision is still `expected_revision`; False if it changed meanwhile.'''
        try:
            result = await self._collection.replace_one(
                {"_id": record.id, "revision": expected_revision}, record.model_dump(by_alias=True),
            )
        except pymongo.errors.DuplicateKeyError as e:
            raise PlaylistNameTakenError(record.name) from e
        return result.matched_count == 1

    async def delete(self, playlist_id: str) -> bool:
        result = await self._collection.delete_one({"_id": playlist_id})
        return result.deleted_count == 1
