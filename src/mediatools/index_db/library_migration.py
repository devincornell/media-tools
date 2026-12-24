"""One-time upgrade of a database written when the gallery had a single root folder.

Stored paths used to be relative to that root (`trip/a.mp4`); they now start with a library name (`Movies/trip/a.mp4`).
The directory and video indexes store absolute paths and need no change.
"""
from __future__ import annotations

import datetime
import os
import typing

from pymongo.asynchronous.database import AsyncDatabase

from .media_job_collection import JOB_PATH_FIELDS

# Set on every converted document, so an interrupted or concurrent upgrade never prefixes a path twice.
_DONE = "library_paths"


def with_library(value: typing.Any, name: str) -> typing.Any:
    '''Prefix the relative path(s) in a string, list or mapping; absolute paths are kept as they are.'''
    if isinstance(value, str):
        if not value or os.path.isabs(value):
            return value
        rel = os.path.normpath(value)
        return name if rel == "." else f"{name}/{rel}"
    if isinstance(value, list):
        return [with_library(v, name) for v in value]
    if isinstance(value, dict):
        return {k: with_library(v, name) for k, v in value.items()}
    return value


def _convert_fields(data: dict[str, typing.Any], name: str) -> dict[str, typing.Any]:
    converted = {k: with_library(v, name) if k in JOB_PATH_FIELDS else v for k, v in data.items()}
    if isinstance(converted.get("graph"), dict):
        converted["graph"] = _convert_graph(converted["graph"], name)
    return converted


def _convert_graph(graph: dict[str, typing.Any], name: str) -> dict[str, typing.Any]:
    nodes = [
        {**node, "sample_path": with_library(node["sample_path"], name)} if node.get("sample_path") else node
        for node in graph.get("nodes", [])
    ]
    return {**graph, "nodes": nodes}


async def has_legacy_paths(database: AsyncDatabase) -> bool:
    for collection in ("favorite_folders", "playback_telemetry", "media_jobs"):
        if await database[collection].find_one({}, {"_id": 1}) is not None:
            return True
    return await database["studio_graphs"].find_one({"graph.nodes.sample_path": {"$type": "string"}}, {"_id": 1}) is not None


async def migrate_to_libraries(database: AsyncDatabase, name: str, before: datetime.datetime) -> None:
    '''Prefix paths stored before `before` with library `name`. Safe to repeat and to run in two processes at once.'''
    pending = {_DONE: {"$exists": False}}

    favorites = database["favorite_folders"]
    old = [doc async for doc in favorites.find({**pending, "created_at": {"$lt": before}})]
    # Longest first: a converted key may equal another old key, which must have been moved out of the way by then.
    for doc in sorted(old, key=lambda doc: len(doc["_id"]), reverse=True):
        await favorites.update_one(
            {"_id": with_library(doc["_id"], name)},
            {"$setOnInsert": {"created_at": doc["created_at"], _DONE: True}},
            upsert=True,
        )
        await favorites.delete_one({"_id": doc["_id"], _DONE: {"$exists": False}})

    def prefixed(field: str) -> dict[str, typing.Any]:
        return {"$cond": [
            {"$eq": [f"${field}", "."]}, {"$literal": name}, {"$concat": [{"$literal": f"{name}/"}, f"${field}"]},
        ]}

    await database["playback_telemetry"].update_many(
        {**pending, "received_at": {"$lt": before}},
        [{"$set": {
            "video_path": prefixed("video_path"), "directory_path": prefixed("directory_path"), _DONE: True,
        }}],
    )

    records, jobs = database["media_jobs"], database["jobs"]
    async for doc in records.find(pending):
        # Records carry no date of their own; a record without a job is unusable either way.
        if await jobs.find_one({"_id": doc["_id"], "created_at": {"$lt": before}}, {"_id": 1}) is None:
            continue
        update = {
            "target_path": with_library(doc.get("target_path"), name),
            "params": _convert_fields(doc.get("params") or {}, name),
            _DONE: True,
        }
        if doc.get("result"):
            update["result"] = _convert_fields(doc["result"], name)
        await records.update_one({"_id": doc["_id"], **pending}, {"$set": update})

    graphs = database["studio_graphs"]
    async for doc in graphs.find({**pending, "updated_at": {"$lt": before}}):
        await graphs.update_one(
            {"_id": doc["_id"], "revision": doc["revision"], **pending},
            {"$set": {"graph": _convert_graph(doc["graph"], name), _DONE: True}},
        )
