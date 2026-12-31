from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime
import typing
import uuid
from collections.abc import AsyncIterator, Collection, Iterable, Sequence
from pathlib import Path

import pydantic
import pymongo.errors
from pymongo import ReplaceOne
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

EntryKind = typing.Literal["folder", "video", "image", "other"]

_LOCK_ID = "tree"
_LEASE_SECONDS = 30
_CHUNK = 1000
_DUPLICATE_KEY = 11000
Query = dict[str, typing.Any]


class GalleryBusyError(Exception):
    '''Another change to the gallery took too long to finish.'''


def _as_utc(value: datetime.datetime | None) -> datetime.datetime | None:
    return value.replace(tzinfo=datetime.UTC) if value is not None and value.tzinfo is None else value


Timestamp = typing.Annotated[datetime.datetime | None, pydantic.AfterValidator(_as_utc)]


class GalleryEntry(pydantic.BaseModel):
    '''One folder or file as the gallery shows it, and where it is on disk.

    `path` is where the user put it; `file` is where the file is. They only agree until one of them is changed.
    '''

    model_config = pydantic.ConfigDict(populate_by_name=True, extra="ignore")

    id: typing.Annotated[str, pydantic.Field(alias="_id")] = pydantic.Field(default_factory=lambda: uuid.uuid4().hex)
    kind: EntryKind
    path: str
    # Files: the absolute path.
    file: str | None = None
    # Folders: absolute folders whose new files appear here. The first one receives files made for this folder, and
    # may not exist yet. No folder on disk belongs to two entries.
    dirs: list[str] = pydantic.Field(default_factory=list)
    hash: str | None = None
    size: int = 0
    mtime: float = 0.0
    res: tuple[int, int] | None = None
    # Folders: whether a scan made it, so that it goes away again with its folder on disk.
    from_disk: bool = True
    removed_at: Timestamp = None
    removal: str | None = None  # shared by everything that was removed together
    # The job that may delete the file of this removed item. Withdrawn when the item or its file changes in any way.
    deletion_job: str | None = None
    missing_since: Timestamp = None  # not found by the last scan; kept so that it can return to its place

    @property
    def visible(self) -> bool:
        return self.removed_at is None and self.missing_since is None

    @property
    def is_folder(self) -> bool:
        return self.kind == "folder"

    @property
    def name(self) -> str:
        return self.path.rpartition("/")[2]

    @property
    def parent(self) -> str:
        '''The containing gallery folder; empty for a library.'''
        return self.path.rpartition("/")[0]

    def to_doc(self) -> dict[str, typing.Any]:
        return {**self.model_dump(by_alias=True), "parent": self.parent, "visible": self.visible}


def _beneath(field: str, prefix: str) -> Query:
    # A range instead of a regex: exact, and always answered from the index. "0" is the character after "/".
    return {field: {"$gte": f"{prefix}/", "$lt": f"{prefix}0"}}


def _within(field: str, prefix: str) -> Query:
    return {"$or": [{field: prefix}, _beneath(field, prefix)]}


def _dirs_within(prefix: str) -> Query:
    # $elemMatch, since each bound of a plain range could be met by a different element of the array.
    return {"$or": [{"dirs": prefix}, {"dirs": {"$elemMatch": {"$gte": f"{prefix}/", "$lt": f"{prefix}0"}}}]}


@dataclasses.dataclass(frozen=True)
class GalleryTreeCollection:
    '''The arrangement of the gallery, independent of the folders on disk.'''

    _entries: AsyncCollection
    _state: AsyncCollection
    lock_timeout: float = 60.0

    @classmethod
    def from_database(cls, database: AsyncDatabase) -> typing.Self:
        return cls(database["gallery_tree"], database["gallery_state"])

    async def create_indexes(self) -> None:
        await self._entries.create_index(
            "path", name="visible_path", unique=True, partialFilterExpression={"visible": True},
        )
        await self._entries.create_index("path", name="path")
        await self._entries.create_index([("parent", 1), ("visible", 1)])
        await self._entries.create_index("file", unique=True, partialFilterExpression={"file": {"$type": "string"}})
        await self._entries.create_index("dirs")
        await self._entries.create_index("hash")
        await self._entries.create_index("removed_at", sparse=True)
        await self._entries.create_index("missing_since", sparse=True)

    # ------------------------------------------------------------ Reading

    async def _find(self, query: Query) -> list[GalleryEntry]:
        return [GalleryEntry.model_validate(doc) async for doc in self._entries.find(query)]

    async def _find_in(self, field: str, values: Collection[str], extra: Query | None = None) -> list[GalleryEntry]:
        items = list(values)
        found: list[GalleryEntry] = []
        for start in range(0, len(items), _CHUNK):
            found += await self._find({field: {"$in": items[start:start + _CHUNK]}, **(extra or {})})
        return found

    async def get(self, entry_id: str) -> GalleryEntry | None:
        found = await self._find({"_id": entry_id})
        return found[0] if found else None

    async def at(self, paths: Collection[str]) -> dict[str, GalleryEntry]:
        '''The visible entries at exactly these gallery paths.'''
        return {e.path: e for e in await self._find_in("path", paths, {"visible": True})}

    async def children(self, path: str) -> list[GalleryEntry]:
        return await self._find({"parent": path, "visible": True})

    async def beneath(self, path: str, kinds: Sequence[EntryKind] | None = None) -> list[GalleryEntry]:
        '''The visible entries anywhere below a gallery folder.'''
        query: Query = {**_beneath("path", path), "visible": True}
        return await self._find({**query, "kind": {"$in": list(kinds)}} if kinds else query)

    async def videos_by_hash(self, hashes: Collection[str]) -> list[GalleryEntry]:
        return await self._find_in("hash", hashes, {"visible": True, "kind": "video"})

    async def by_hash(self, hashes: Collection[str]) -> list[GalleryEntry]:
        '''Every entry with one of `hashes`, including removed and missing ones.'''
        return await self._find_in("hash", hashes)

    async def by_file(self, files: Collection[str]) -> list[GalleryEntry]:
        return await self._find_in("file", files)

    async def by_dir(self, dirs: Collection[str]) -> list[GalleryEntry]:
        '''The folders, including removed and missing ones, that any of `dirs` belongs to.'''
        return await self._find_in("dirs", dirs)

    async def on_disk(self, root: Path) -> list[GalleryEntry]:
        '''Everything stored at or beneath a folder on disk, including removed and missing entries.'''
        return await self._find(_within("file", str(root))) + await self._find(_dirs_within(str(root)))

    async def hidden_at(self, paths: Collection[str]) -> list[GalleryEntry]:
        '''Removed and missing entries whose place was exactly one of `paths`.'''
        return await self._find_in("path", paths, {"visible": False})

    async def missing(self) -> list[GalleryEntry]:
        return await self._find({"missing_since": {"$type": "date"}})

    async def removed(self, removals: Collection[str] | None = None) -> list[GalleryEntry]:
        if removals is not None:
            return await self._find_in("removal", removals)
        return await self._find({"removed_at": {"$type": "date"}})

    async def in_place(self, path: str) -> list[GalleryEntry]:
        '''Every entry at or beneath a gallery path, including removed and missing ones.'''
        return await self._find(_within("path", path))

    async def everything(self) -> list[GalleryEntry]:
        return await self._find({})

    # ------------------------------------------------------------ Writing (hold `lock`)

    async def write(self, entries: Iterable[GalleryEntry]) -> None:
        '''Insert or replace entries. They may take each other's places.'''
        docs = [e.to_doc() for e in entries]
        for start in range(0, len(docs), _CHUNK):
            batch = docs[start:start + _CHUNK]
            try:
                await self._replace(batch)
            except pymongo.errors.BulkWriteError as e:
                if any(error.get("code") != _DUPLICATE_KEY for error in e.details["writeErrors"]):
                    raise
                # An entry is still where another one belongs. Clear all their places first.
                await self._entries.update_many({"_id": {"$in": [d["_id"] for d in docs]}}, {"$set": {"visible": False}})
                for again in range(0, len(docs), _CHUNK):
                    await self._replace(docs[again:again + _CHUNK])
                return

    async def _replace(self, docs: list[dict[str, typing.Any]]) -> None:
        await self._entries.bulk_write([ReplaceOne({"_id": d["_id"]}, d, upsert=True) for d in docs], ordered=False)

    async def delete(self, ids: Collection[str]) -> int:
        items, deleted = list(ids), 0
        for start in range(0, len(items), _CHUNK):
            deleted += (await self._entries.delete_many({"_id": {"$in": items[start:start + _CHUNK]}})).deleted_count
        return deleted

    async def move_subtree(self, old: str, new: str) -> None:
        '''Move everything at or beneath gallery path `old` to `new`, hidden entries included. Nothing visible may be
        at `new` yet.'''
        def moved(field: str) -> Query:
            rest = {"$substrCP": [f"${field}", len(old), {"$strLenCP": f"${field}"}]}
            return {"$concat": [{"$literal": new}, rest]}

        await self._entries.update_many(_within("path", old), [{"$set": {
            "path": moved("path"),
            "parent": {"$cond": [
                {"$eq": ["$path", {"$literal": old}]}, {"$literal": new.rpartition("/")[0]}, moved("parent"),
            ]},
        }}])

    async def hide(self, path: str, removed_at: datetime.datetime, removal: str) -> None:
        '''Mark everything at or beneath `path` that isn't removed yet as removed.'''
        await self._entries.update_many(
            {**_within("path", path), "removed_at": None},
            {"$set": {"removed_at": removed_at, "removal": removal, "visible": False}},
        )

    async def approve_deletion(self, ids: Collection[str], job_id: str) -> None:
        items = list(ids)
        for start in range(0, len(items), _CHUNK):
            await self._entries.update_many(
                {"_id": {"$in": items[start:start + _CHUNK]}, "removed_at": {"$type": "date"}, "missing_since": None},
                {"$set": {"deletion_job": job_id}},
            )

    # ------------------------------------------------------------ Lock

    @contextlib.asynccontextmanager
    async def lock(self) -> AsyncIterator[None]:
        '''Hold the only right to change the tree, across all server and worker processes.'''
        token = uuid.uuid4().hex
        deadline = asyncio.get_running_loop().time() + self.lock_timeout
        while not await self._acquire(token):
            if asyncio.get_running_loop().time() > deadline:
                raise GalleryBusyError("The gallery is being updated by a scan. Try again in a moment.")
            await asyncio.sleep(0.05)
        renewal = asyncio.create_task(self._renew(token))
        try:
            yield
        finally:
            renewal.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await renewal
            await self._state.delete_one({"_id": _LOCK_ID, "token": token})

    async def _acquire(self, token: str) -> bool:
        # The server's clock decides, so that the clocks of the machines sharing the database don't matter.
        lease: list[Query] = [{"$set": {"token": token, "expires": {"$add": ["$$NOW", _LEASE_SECONDS * 1000]}}}]
        taken_over = await self._state.update_one({"_id": _LOCK_ID, "$expr": {"$lt": ["$expires", "$$NOW"]}}, lease)
        if taken_over.matched_count == 1:
            return True
        try:
            created = await self._state.update_one({"_id": _LOCK_ID, "token": token}, lease, upsert=True)
        except pymongo.errors.DuplicateKeyError:
            return False
        return created.matched_count == 1 or created.upserted_id is not None

    async def _renew(self, token: str) -> None:
        while True:
            await asyncio.sleep(_LEASE_SECONDS / 3)
            with contextlib.suppress(pymongo.errors.PyMongoError):
                await self._state.update_one(
                    {"_id": _LOCK_ID, "token": token},
                    [{"$set": {"expires": {"$add": ["$$NOW", _LEASE_SECONDS * 1000]}}}],
                )
