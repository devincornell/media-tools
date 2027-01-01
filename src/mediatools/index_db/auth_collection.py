from __future__ import annotations

import dataclasses
import datetime
import typing

import pymongo.errors
from pymongo import ASCENDING, IndexModel, ReturnDocument
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from ..application.auth import StoredSession, StoredUser, UsernameTakenError
from ..contracts.auth import UserRole

AUTH_USERS_COLLECTION = "auth_users"
AUTH_SESSIONS_COLLECTION = "auth_sessions"


@dataclasses.dataclass(frozen=True)
class MongoAuthStore:
    """MongoDB persistence for local users and hashed opaque sessions."""

    users: AsyncCollection
    sessions: AsyncCollection

    @classmethod
    def from_database(cls, database: AsyncDatabase) -> typing.Self:
        return cls(database[AUTH_USERS_COLLECTION], database[AUTH_SESSIONS_COLLECTION])

    async def create_indexes(self) -> None:
        await self.users.create_indexes(
            [
                IndexModel([("username_key", ASCENDING)], unique=True),
                IndexModel(
                    [("initial_admin", ASCENDING)],
                    unique=True,
                    partialFilterExpression={"initial_admin": True},
                ),
            ]
        )
        await self.sessions.create_indexes(
            [
                IndexModel([("token_hash", ASCENDING)], unique=True),
                IndexModel([("expires_at", ASCENDING)], expireAfterSeconds=0),
                IndexModel([("user_id", ASCENDING)]),
            ]
        )

    async def has_users(self) -> bool:
        return await self.users.find_one({}, projection={"_id": 1}) is not None

    async def insert_user(self, record: StoredUser) -> None:
        try:
            await self.users.insert_one(_user_document(record))
        except pymongo.errors.DuplicateKeyError as e:
            raise UsernameTakenError(record.username) from e

    async def list_users(self) -> list[StoredUser]:
        cursor = self.users.find({}).sort(
            [("username_key", ASCENDING), ("_id", ASCENDING)]
        )
        return [_user_record(document) async for document in cursor]

    async def get_user(self, user_id: str) -> StoredUser | None:
        document = await self.users.find_one({"_id": user_id})
        return None if document is None else _user_record(document)

    async def find_user_by_username_key(
        self, username_key_value: str
    ) -> StoredUser | None:
        document = await self.users.find_one({"username_key": username_key_value})
        return None if document is None else _user_record(document)

    async def set_user_disabled(
        self, user_id: str, disabled: bool
    ) -> StoredUser | None:
        document = await self.users.find_one_and_update(
            {"_id": user_id},
            {"$set": {"disabled": disabled}},
            return_document=ReturnDocument.AFTER,
        )
        return None if document is None else _user_record(document)

    async def insert_session(self, record: StoredSession) -> None:
        await self.sessions.insert_one(_session_document(record))

    async def find_session(self, token_hash: str) -> StoredSession | None:
        document = await self.sessions.find_one(
            {
                "token_hash": token_hash,
                "expires_at": {"$gt": datetime.datetime.now(datetime.UTC)},
            }
        )
        return None if document is None else _session_record(document)

    async def delete_session(self, token_hash: str) -> bool:
        return (
            await self.sessions.delete_one({"token_hash": token_hash})
        ).deleted_count == 1

    async def delete_user_sessions(self, user_id: str) -> int:
        return (await self.sessions.delete_many({"user_id": user_id})).deleted_count


def _as_utc(value: datetime.datetime) -> datetime.datetime:
    return (
        value.replace(tzinfo=datetime.UTC)
        if value.tzinfo is None
        else value.astimezone(datetime.UTC)
    )


def _user_document(record: StoredUser) -> dict[str, object]:
    return {
        "_id": record.id,
        "username": record.username,
        "username_key": record.username_key,
        "role": record.role.value,
        "password_algorithm": record.password_algorithm,
        "password_iterations": record.password_iterations,
        "password_salt": record.password_salt,
        "password_hash": record.password_hash,
        "disabled": record.disabled,
        "created_at": record.created_at,
        "initial_admin": record.initial_admin,
    }


def _user_record(document: dict[str, object]) -> StoredUser:
    return StoredUser(
        id=str(document["_id"]),
        username=str(document["username"]),
        username_key=str(document["username_key"]),
        role=UserRole(str(document["role"])),
        password_algorithm=str(document["password_algorithm"]),
        password_iterations=int(typing.cast(int, document["password_iterations"])),
        password_salt=str(document["password_salt"]),
        password_hash=str(document["password_hash"]),
        disabled=bool(document["disabled"]),
        created_at=_as_utc(typing.cast(datetime.datetime, document["created_at"])),
        initial_admin=bool(document.get("initial_admin", False)),
    )


def _session_document(record: StoredSession) -> dict[str, object]:
    return {
        "token_hash": record.token_hash,
        "user_id": record.user_id,
        "created_at": record.created_at,
        "expires_at": record.expires_at,
    }


def _session_record(document: dict[str, object]) -> StoredSession:
    return StoredSession(
        token_hash=str(document["token_hash"]),
        user_id=str(document["user_id"]),
        created_at=_as_utc(typing.cast(datetime.datetime, document["created_at"])),
        expires_at=_as_utc(typing.cast(datetime.datetime, document["expires_at"])),
    )
