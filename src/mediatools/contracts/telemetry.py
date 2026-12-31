from __future__ import annotations

import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class _TelemetryContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


TelemetryEventType = Literal[
    "play",
    "progress",
    "pause",
    "seeked",
    "ratechange",
    "volumechange",
    "fullscreenchange",
    "ended",
    "error",
    "session_end",
]

TelemetryPlayer = Literal["gallery", "reels", "clip_stream", "playlist"]


class TelemetryEvent(_TelemetryContract):
    """One idempotent browser playback event."""

    event_id: Annotated[str, Field(min_length=1, max_length=100)]
    session_id: Annotated[str, Field(min_length=1, max_length=100)]
    viewer_id: Annotated[str, Field(min_length=1, max_length=100)]
    video_path: Annotated[str, Field(min_length=1, max_length=4_096)]
    video_title: Annotated[str | None, Field(max_length=500)] = None
    player: TelemetryPlayer
    event_type: TelemetryEventType
    occurred_at: datetime.datetime
    watch_delta_seconds: Annotated[float, Field(ge=0.0, le=3_600.0)] = 0.0
    position_seconds: Annotated[float, Field(ge=0.0)] = 0.0
    media_duration_seconds: Annotated[float | None, Field(ge=0.0)] = None
    playback_rate: Annotated[float, Field(gt=0.0, le=16.0)] = 1.0
    volume: Annotated[float, Field(ge=0.0, le=1.0)] = 1.0
    muted: bool = False
    fullscreen: bool = False
    viewport_width: Annotated[int | None, Field(ge=0)] = None
    viewport_height: Annotated[int | None, Field(ge=0)] = None
    error_message: Annotated[str | None, Field(max_length=1_000)] = None


class TelemetryAccepted(_TelemetryContract):
    accepted: bool = True


class TelemetryOverview(_TelemetryContract):
    watch_seconds: float = 0.0
    play_count: int = 0
    session_count: int = 0
    viewer_count: int = 0
    completion_count: int = 0
    seek_count: int = 0
    error_count: int = 0
    video_count: int = 0
    directory_count: int = 0


class VideoTelemetrySummary(_TelemetryContract):
    video_path: str
    video_title: str | None = None
    directory_path: str
    watch_seconds: float
    play_count: int
    session_count: int
    viewer_count: int
    completion_count: int
    completion_rate: float
    average_watch_seconds: float
    seek_count: int
    error_count: int
    last_watched_at: datetime.datetime


class PathTelemetrySummary(_TelemetryContract):
    path: str
    watch_seconds: float
    play_count: int
    session_count: int
    viewer_count: int
    completion_count: int
    average_watch_seconds: float
    video_count: int
    seek_count: int
    error_count: int
    last_watched_at: datetime.datetime


class TelemetryDay(_TelemetryContract):
    date: str
    watch_seconds: float
    play_count: int
    session_count: int
    completion_count: int
    error_count: int


class TelemetryDashboard(_TelemetryContract):
    generated_at: datetime.datetime
    since: datetime.datetime | None
    days: int
    overview: TelemetryOverview
    videos: list[VideoTelemetrySummary]
    paths: list[PathTelemetrySummary]
    daily: list[TelemetryDay]
