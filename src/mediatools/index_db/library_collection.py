from __future__ import annotations

import dataclasses
import datetime
import typing
from pathlib import Path

import pydantic
import pymongo.errors
from pymongo import ReturnDocument
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

_STATE_ID = "state"


def _now() -> datetime.datetime:
    # MongoDB stores milliseconds; truncating keeps a value equal to itself after a round trip.
    now = datetime.datetime.now(datetime.UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _as_utc(value: datetime.datetime) -> datetime.datetime:
    return value.replace(tzinfo=datetime.UTC) if value.tzinfo is None else value


class LibraryExistsError(Exception):
    '''Another library already has this name or folder.'''


class LibraryRecord(pydantic.BaseModel):
    '''A media library: a named folder (`_id` is the name).'''

    model_config = pydantic.ConfigDict(populate_by_name=True, extra="ignore", frozen=True)

    name: typing.Annotated[str, pydantic.Field(alias="_id")]
    path_str: str
    created_at: typing.Annotated[datetime.datetime, pydantic.AfterValidator(_as_utc)] = pydantic.Field(default_factory=_now)

    @property
    def path(self) -> Path:
        return Path(self.path_str)


class LibraryState(pydantic.BaseModel):
    '''Bookkeeping that keeps startup from repeating one-time work.'''

    model_config = pydantic.ConfigDict(extra="ignore")

    started_at: typing.Annotated[datetime.datetime, pydantic.AfterValidator(_as_utc)]
    seeded_roots: list[str] = []
    paths_migrated: bool = False


@dataclasses.dataclass(frozen=True)
class LibraryCollection:
    _libraries: AsyncCollection
    _state: AsyncCollection

    @classmethod
    def from_database(cls, database: AsyncDatabase) -> typing.Self:
        return cls(database["libraries"], database["library_state"])

    async def create_indexes(self) -> None:
        await self._libraries.create_index("path_str", unique=True)

    async def list_all(self) -> list[LibraryRecord]:
        return [LibraryRecord.model_validate(doc) async for doc in self._libraries.find({}).sort("_id", 1)]

    async def insert(self, record: LibraryRecord) -> None:
        try:
            await self._libraries.insert_one(record.model_dump(by_alias=True))
        except pymongo.errors.DuplicateKeyError as e:
            raise LibraryExistsError(record.name) from e

    async def delete(self, name: str) -> bool:
        return (await self._libraries.delete_one({"_id": name})).deleted_count == 1

    async def state(self) -> LibraryState:
        '''The bookkeeping document, created on first use so that concurrent starters share one `started_at`.'''
        doc = await self._state.find_one_and_update(
            {"_id": _STATE_ID}, {"$setOnInsert": {"started_at": _now()}}, upsert=True, return_document=ReturnDocument.AFTER,
        )
        return LibraryState.model_validate(doc)

    async def mark_seeded(self, root: Path) -> None:
        await self._state.update_one({"_id": _STATE_ID}, {"$addToSet": {"seeded_roots": str(root)}})

    async def mark_migrated(self) -> None:
        await self._state.update_one({"_id": _STATE_ID}, {"$set": {"paths_migrated": True}})
