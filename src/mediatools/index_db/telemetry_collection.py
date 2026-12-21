from __future__ import annotations

import asyncio
import dataclasses
import datetime
import typing

import pymongo.errors
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from mediatools.contracts import (
    PathTelemetrySummary,
    TelemetryDashboard,
    TelemetryDay,
    TelemetryEvent,
    TelemetryOverview,
    VideoTelemetrySummary,
)


@dataclasses.dataclass(frozen=True)
class TelemetryCollection:
    """Append-only, idempotent browser playback events and their aggregate analytics."""

    _collection: AsyncCollection

    @classmethod
    def from_database(
        cls, database: AsyncDatabase, collection_name: str = "playback_telemetry"
    ) -> typing.Self:
        return cls(database[collection_name])

    async def create_indexes(self) -> None:
        await self._collection.create_index("received_at")
        await self._collection.create_index([("video_path", 1), ("received_at", -1)])
        await self._collection.create_index(
            [("directory_path", 1), ("received_at", -1)]
        )
        await self._collection.create_index([("session_id", 1), ("received_at", -1)])

    async def record(
        self,
        event: TelemetryEvent,
        directory_path: str,
        received_at: datetime.datetime,
    ) -> bool:
        document = event.model_dump()
        document.update(
            _id=event.event_id,
            directory_path=directory_path,
            received_at=received_at,
        )
        try:
            await self._collection.insert_one(document)
            return True
        except pymongo.errors.DuplicateKeyError:
            return False

    async def summary(
        self,
        since: datetime.datetime | None,
        days: int,
        limit: int,
        generated_at: datetime.datetime,
    ) -> TelemetryDashboard:
        match = {"received_at": {"$gte": since}} if since is not None else {}
        video_task = self._groups(match, "video_path", limit)
        path_task = self._groups(match, "directory_path", limit)
        daily_task = self._daily(match)
        totals_task = self._totals(match)
        videos_raw, paths_raw, daily_raw, totals_raw = await asyncio.gather(
            video_task,
            path_task,
            daily_task,
            totals_task,
        )

        videos = [
            VideoTelemetrySummary.model_validate(
                {
                    **row,
                    "completion_rate": _ratio(
                        row["completion_count"], row["session_count"]
                    ),
                    "average_watch_seconds": _ratio(
                        row["watch_seconds"], row["session_count"]
                    ),
                }
            )
            for row in videos_raw
        ]
        paths = [
            PathTelemetrySummary.model_validate(
                {
                    **row,
                    "average_watch_seconds": _ratio(
                        row["watch_seconds"], row["session_count"]
                    ),
                }
            )
            for row in paths_raw
        ]
        return TelemetryDashboard(
            generated_at=generated_at,
            since=since,
            days=days,
            overview=TelemetryOverview.model_validate(totals_raw),
            videos=videos,
            paths=paths,
            daily=[TelemetryDay.model_validate(row) for row in daily_raw],
        )

    async def _groups(
        self,
        match: dict[str, typing.Any],
        field: str,
        limit: int,
    ) -> list[dict[str, typing.Any]]:
        output = "video_path" if field == "video_path" else "path"
        group: dict[str, typing.Any] = {
            "_id": f"${field}",
            "watch_seconds": {"$sum": "$watch_delta_seconds"},
            "play_count": _event_count("play"),
            "session_count": {"$addToSet": "$session_id"},
            "viewer_count": {"$addToSet": "$viewer_id"},
            "completion_count": _event_count("ended"),
            "seek_count": _event_count("seeked"),
            "error_count": _event_count("error"),
            "last_watched_at": {"$max": "$received_at"},
        }
        if field == "video_path":
            group["video_title"] = {"$last": "$video_title"}
            group["directory_path"] = {"$first": "$directory_path"}
        else:
            group["video_count"] = {"$addToSet": "$video_path"}
        projection: dict[str, typing.Any] = {
            "_id": 0,
            output: "$_id",
            "watch_seconds": 1,
            "play_count": 1,
            "session_count": {"$size": "$session_count"},
            "viewer_count": {"$size": "$viewer_count"},
            "completion_count": 1,
            "seek_count": 1,
            "error_count": 1,
            "last_watched_at": 1,
        }
        if field == "video_path":
            projection["video_title"] = 1
            projection["directory_path"] = 1
        else:
            projection["video_count"] = {"$size": "$video_count"}
        pipeline: list[dict[str, typing.Any]] = [
            {"$match": match},
            {"$sort": {"received_at": 1}},
            {"$group": group},
            {"$project": projection},
            {"$sort": {"watch_seconds": -1, "play_count": -1, output: 1}},
            {"$limit": limit},
        ]
        cursor = await self._collection.aggregate(pipeline)
        return [row async for row in cursor]

    async def _daily(self, match: dict[str, typing.Any]) -> list[dict[str, typing.Any]]:
        pipeline: list[dict[str, typing.Any]] = [
            {"$match": match},
            {
                "$group": {
                    "_id": {
                        "$dateToString": {"format": "%Y-%m-%d", "date": "$received_at"}
                    },
                    "watch_seconds": {"$sum": "$watch_delta_seconds"},
                    "play_count": _event_count("play"),
                    "session_count": {"$addToSet": "$session_id"},
                    "completion_count": _event_count("ended"),
                    "error_count": _event_count("error"),
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "date": "$_id",
                    "watch_seconds": 1,
                    "play_count": 1,
                    "session_count": {"$size": "$session_count"},
                    "completion_count": 1,
                    "error_count": 1,
                }
            },
            {"$sort": {"date": 1}},
        ]
        cursor = await self._collection.aggregate(pipeline)
        return [row async for row in cursor]

    async def _totals(self, match: dict[str, typing.Any]) -> dict[str, typing.Any]:
        pipeline: list[dict[str, typing.Any]] = [
            {"$match": match},
            {
                "$group": {
                    "_id": None,
                    "watch_seconds": {"$sum": "$watch_delta_seconds"},
                    "play_count": _event_count("play"),
                    "session_count": {"$addToSet": "$session_id"},
                    "viewer_count": {"$addToSet": "$viewer_id"},
                    "completion_count": _event_count("ended"),
                    "seek_count": _event_count("seeked"),
                    "error_count": _event_count("error"),
                    "video_count": {"$addToSet": "$video_path"},
                    "directory_count": {"$addToSet": "$directory_path"},
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "watch_seconds": 1,
                    "play_count": 1,
                    "session_count": {"$size": "$session_count"},
                    "viewer_count": {"$size": "$viewer_count"},
                    "completion_count": 1,
                    "seek_count": 1,
                    "error_count": 1,
                    "video_count": {"$size": "$video_count"},
                    "directory_count": {"$size": "$directory_count"},
                }
            },
        ]
        cursor = await self._collection.aggregate(pipeline)
        rows = [row async for row in cursor]
        return rows[0] if rows else {}


def _event_count(event_type: str) -> dict[str, typing.Any]:
    return {"$sum": {"$cond": [{"$eq": ["$event_type", event_type]}, 1, 0]}}


def _ratio(numerator: float, denominator: int) -> float:
    return float(numerator) / denominator if denominator else 0.0
