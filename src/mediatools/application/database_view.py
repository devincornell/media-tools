from __future__ import annotations

import dataclasses
import datetime
import re
import typing

from pydantic import JsonValue
from pymongo.asynchronous.database import AsyncDatabase

from ..contracts.settings import CollectionView, DatabaseView, DocumentPage
from ..index_db import SECRET_SETTINGS, SETTINGS_COLLECTION
from .errors import CollectionNotFoundError

MAX_TEXT = 500
MAX_ITEMS = 25
HIDDEN = "(hidden)"

_DESCRIPTIONS = {
    "auth_sessions": "Hashed opaque sessions for local users",
    "auth_users": "Local users, roles, and password verifiers",
    "content_metadata": "Notes, tags, chapters, ratings, and watch state by content hash",
    "favorite_folders": "Favorite folders",
    "favorites": "Favorite videos",
    "gallery_state": "Lock held while the gallery's structure is changed",
    "gallery_history": "Exact before-and-after snapshots of gallery changes",
    "gallery_history_snapshots": "Chunked snapshots used for safe gallery rollback",
    "gallery_issues": "Persisted storage and duplicate conflict findings",
    "gallery_tree": "Where every file and folder is in the gallery, and which file on disk it is",
    "job_logs": "Log lines of jobs, kept for 30 days",
    "jobs": "Job queue and history",
    "libraries": "Libraries and their folders",
    "library_state": "One-time upgrades that were already done",
    "library_health": "Historical storage and index health snapshots",
    "media_dir_index": "Every scanned folder on disk with its files",
    "media_jobs": "Parameters and results of media jobs",
    "playback_telemetry": "Playback events",
    "playlists": "Playlists and the videos in them",
    SETTINGS_COLLECTION: "The settings on this page",
    "studio_graphs": "Saved ffstudio graphs",
    "video_file_index": "Probe data and subtitles of every video",
}


@dataclasses.dataclass(frozen=True)
class DatabaseService:
    '''Read-only view of the database behind the site.'''

    database: AsyncDatabase

    async def overview(self) -> DatabaseView:
        info = await self.database.command("buildInfo")
        collections = []
        for name in await self._names():
            stats: dict[str, typing.Any] = {}
            async for row in await self.database[name].aggregate([{"$collStats": {"storageStats": {}}}]):
                stats = row["storageStats"]
            collections.append(CollectionView(
                name=name,
                description=_DESCRIPTIONS.get(name),
                documents=int(stats.get("count", 0)),
                size=int(stats.get("size", 0)),
                disk_size=int(stats.get("storageSize", 0)) + int(stats.get("totalIndexSize", 0)),
            ))
        return DatabaseView(
            name=self.database.name,
            servers=sorted(f"{host}:{port}" for host, port in self.database.client.nodes),
            version=str(info["version"]),
            collections=collections,
        )

    async def documents(self, collection: str, prefix: str = "", limit: int = 20, offset: int = 0) -> DocumentPage:
        '''A page of a collection, optionally only the documents whose ID or file path starts with `prefix`.'''
        if collection not in await self._names():
            raise CollectionNotFoundError(f"There is no collection named {collection!r}.")
        source = self.database[collection]
        starts = {"$regex": f"^{re.escape(prefix)}"}
        query = {"$or": [{"_id": starts}, {"path_str": starts}]} if prefix else {}
        total = await source.count_documents(query) if query else await source.estimated_document_count()
        secrets = (
            SECRET_SETTINGS
            if collection == SETTINGS_COLLECTION
            else {"password_hash", "password_salt"}
            if collection == "auth_users"
            else {"token_hash"}
            if collection == "auth_sessions"
            else frozenset()
        )
        return DocumentPage(
            collection=collection,
            total=total,
            documents=[
                {k: HIDDEN if k in secrets else _plain(v) for k, v in doc.items()}
                async for doc in source.find(query).sort("_id", 1).skip(offset).limit(limit)
            ],
        )

    async def _names(self) -> list[str]:
        names = await self.database.list_collection_names(filter={"type": "collection"})
        return sorted(n for n in names if not n.startswith("system."))


def _plain(value: object) -> JsonValue:
    '''`value` as JSON, with MongoDB's own types as text and anything long shortened.'''
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return value if value - value == 0 else str(value)  # JSON has no infinity or NaN
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT else f"{value[:MAX_TEXT]}\u2026 ({len(value) - MAX_TEXT:,} more characters)"
    if isinstance(value, datetime.datetime):
        return value.replace(tzinfo=datetime.UTC).isoformat() if value.tzinfo is None else value.isoformat()
    if isinstance(value, bytes):
        return f"({len(value):,} bytes)"
    if isinstance(value, dict):
        shown: dict[str, JsonValue] = {str(k): _plain(v) for k, v in list(value.items())[:MAX_ITEMS]}
        if len(value) > MAX_ITEMS:
            shown["\u2026"] = f"{len(value) - MAX_ITEMS:,} more"
        return shown
    if isinstance(value, list):
        items = [_plain(v) for v in value[:MAX_ITEMS]]
        return [*items, f"\u2026 {len(value) - MAX_ITEMS:,} more"] if len(value) > MAX_ITEMS else items
    return str(value)
