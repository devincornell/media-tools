from __future__ import annotations

import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

WatchState = Literal["unwatched", "watching", "watched"]


class _MetadataContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MediaChapter(_MetadataContract):
    title: Annotated[str, Field(min_length=1, max_length=300, description="Chapter title.")]
    start_seconds: Annotated[float, Field(ge=0, description="Chapter start offset in seconds.")]
    end_seconds: Annotated[float | None, Field(ge=0, description="Optional chapter end offset in seconds.")] = None

    @model_validator(mode="after")
    def valid_range(self) -> MediaChapter:
        if self.end_seconds is not None and self.end_seconds <= self.start_seconds:
            raise ValueError("end_seconds must be greater than start_seconds")
        return self


class ContentMetadata(_MetadataContract):
    content_hash: Annotated[str, Field(min_length=1, max_length=500, description="Stable content hash used as the metadata key.")]
    notes: Annotated[str, Field(max_length=100_000, description="Free-form notes about the content.")]
    rating: Annotated[int | None, Field(ge=0, le=5, description="Optional zero-to-five star rating.")]
    tags: Annotated[list[str], Field(description="Normalized tags associated with the content.")]
    custom_fields: Annotated[dict[str, JsonValue], Field(description="Arbitrary JSON-compatible application fields.")]
    chapters: Annotated[list[MediaChapter], Field(description="Chapter markers in playback order.")]
    resume_position_seconds: Annotated[float, Field(ge=0, description="Last saved playback resume offset.")]
    watch_state: Annotated[WatchState, Field(description="Unwatched, in-progress, or watched state.")]
    watch_count: Annotated[int, Field(ge=0, description="Number of completed watches.")]
    last_watched_at: Annotated[datetime.datetime | None, Field(description="Last watch-state update time (UTC).")]
    revision: Annotated[int, Field(ge=1, description="Optimistic-concurrency revision.")]
    created_at: Annotated[datetime.datetime, Field(description="Metadata creation time (UTC).")]
    updated_at: Annotated[datetime.datetime, Field(description="Metadata update time (UTC).")]


class ContentMetadataUpdate(_MetadataContract):
    notes: Annotated[str | None, Field(max_length=100_000, description="Replacement notes; null leaves unchanged.")] = None
    rating: Annotated[int | None, Field(ge=0, le=5, description="Replacement rating. Use null carefully: omitted leaves unchanged, while null clears the rating.")] = None
    tags: Annotated[list[str] | None, Field(description="Replacement tag list.")] = None
    custom_fields: Annotated[dict[str, JsonValue] | None, Field(description="Replacement custom fields.")] = None
    chapters: Annotated[list[MediaChapter] | None, Field(description="Replacement chapter list.")] = None
    resume_position_seconds: Annotated[float | None, Field(ge=0, description="Replacement resume position.")] = None
    watch_state: Annotated[WatchState | None, Field(description="Replacement watch state.")] = None
    watch_count: Annotated[int | None, Field(ge=0, description="Replacement completed-watch count.")] = None
    last_watched_at: Annotated[datetime.datetime | None, Field(description="Replacement last-watched time.")] = None


class ContentWatchUpdate(_MetadataContract):
    resume_position_seconds: Annotated[float, Field(ge=0, description="Playback offset to resume from.")]
    watch_state: Annotated[WatchState, Field(description="New watch state.")]
    completed: Annotated[bool, Field(description="Whether this update represents a newly completed watch.")] = False
    watched_at: Annotated[datetime.datetime | None, Field(description="Optional event time; defaults to server time.")] = None


class ContentMetadataPage(_MetadataContract):
    items: Annotated[list[ContentMetadata], Field(description="Metadata records in content-hash order.")]
    total: Annotated[int, Field(ge=0, description="Total stored metadata records.")]
