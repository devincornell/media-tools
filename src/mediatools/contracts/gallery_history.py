from __future__ import annotations

import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

EntryKind = Literal["folder", "video", "image", "other"]


def _as_utc(value: datetime.datetime) -> datetime.datetime:
    return value.replace(tzinfo=datetime.UTC) if value.tzinfo is None else value


HistoryTimestamp = Annotated[datetime.datetime, AfterValidator(_as_utc)]


class _HistoryContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class GalleryEntrySnapshot(_HistoryContract):
    """An exact, transport-safe copy of a gallery-tree entry."""

    id: Annotated[str, Field(description="Stable gallery-entry identifier.")]
    kind: Annotated[EntryKind, Field(description="Folder or media-entry kind.")]
    path: Annotated[str, Field(description="Gallery path at the time of the snapshot.")]
    file: Annotated[str | None, Field(description="Absolute disk file, for file entries.")]
    dirs: Annotated[list[str], Field(description="Absolute disk folders associated with a folder entry.")]
    hash: Annotated[str | None, Field(description="Content hash, when one is available.")]
    size: Annotated[int, Field(description="Indexed file size in bytes.")]
    mtime: Annotated[float, Field(description="Indexed file modification time.")]
    res: Annotated[tuple[int, int] | None, Field(description="Image or video dimensions, when known.")]
    from_disk: Annotated[bool, Field(description="Whether a scan originally created the entry.")]
    removed_at: Annotated[HistoryTimestamp | None, Field(description="Gallery removal time, if removed.")]
    removal: Annotated[str | None, Field(description="Identifier shared by a removal group.")]
    deletion_job: Annotated[str | None, Field(description="Approved disk-deletion job identifier.")]
    missing_since: Annotated[HistoryTimestamp | None, Field(description="Time the indexed item became unavailable.")]


class GalleryHistoryRecord(_HistoryContract):
    id: Annotated[str, Field(description="History event identifier.")]
    action: Annotated[str, Field(description="Machine-readable description of the gallery change.")]
    description: Annotated[str, Field(description="Optional human-readable description.")]
    before: Annotated[list[GalleryEntrySnapshot], Field(description="Exact complete tree state before the change.")]
    after: Annotated[list[GalleryEntrySnapshot], Field(description="Exact complete tree state after the change.")]
    created_at: Annotated[HistoryTimestamp, Field(description="When the event was recorded (UTC).")]
    rolled_back_at: Annotated[HistoryTimestamp | None, Field(description="When this event was rolled back, if applicable.")]
    actor: Annotated[str, Field(description="User who made the change, or local for single-user mode.")] = "local"
    actor_id: Annotated[
        str | None, Field(description="Stable authenticated user identifier, when local authentication was enforced.")
    ] = None
    entry_count: Annotated[
        int, Field(ge=0, description="Number of entries in the resulting snapshot, retained on compact list reads.")
    ] = 0


class GalleryHistoryItem(_HistoryContract):
    id: Annotated[str, Field(description="History event identifier.")]
    action: Annotated[str, Field(description="Machine-readable description of the gallery change.")]
    description: Annotated[str, Field(description="Human-readable description.")]
    entry_count: Annotated[int, Field(ge=0, description="Number of entries in the resulting complete snapshot.")]
    created_at: Annotated[HistoryTimestamp, Field(description="When the event was recorded (UTC).")]
    rolled_back_at: Annotated[HistoryTimestamp | None, Field(description="When this event was rolled back, if applicable.")]
    actor: Annotated[str, Field(description="User who made the change, or local for single-user mode.")] = "local"
    actor_id: Annotated[str | None, Field(description="Stable authenticated user identifier, when available.")] = None


class GalleryHistoryPage(_HistoryContract):
    items: Annotated[list[GalleryHistoryItem], Field(description="History events, newest first, without full snapshots.")]
    total: Annotated[int, Field(ge=0, description="Total matching history events.")]


class GalleryRollbackResult(_HistoryContract):
    history: Annotated[GalleryHistoryItem, Field(description="Compact event after rollback.")]
    restored_entries: Annotated[int, Field(ge=0, description="Number of entries in the restored tree snapshot.")]
