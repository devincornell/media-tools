from __future__ import annotations

import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from .gallery_issues import GalleryIssueKind


class _HealthContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LibraryHealth(_HealthContract):
    name: Annotated[str, Field(description="Configured library name.")]
    path: Annotated[str, Field(description="Absolute library root.")]
    available: Annotated[bool, Field(description="Whether the configured library root is currently a directory.")]
    total_bytes: Annotated[int | None, Field(ge=0, description="Filesystem capacity, when available.")]
    used_bytes: Annotated[int | None, Field(ge=0, description="Filesystem use, when available.")]
    free_bytes: Annotated[int | None, Field(ge=0, description="Filesystem free space, when available.")]
    entry_count: Annotated[int, Field(ge=0, description="Gallery entries belonging to this library.")]
    file_count: Annotated[int, Field(ge=0, description="Visible and hidden file entries belonging to this library.")]
    video_count: Annotated[int, Field(ge=0, description="Video entries belonging to this library.")]
    image_count: Annotated[int, Field(ge=0, description="Image entries belonging to this library.")]
    folder_count: Annotated[int, Field(ge=0, description="Folder entries belonging to this library.")]
    missing_count: Annotated[int, Field(ge=0, description="Entries marked missing or absent from disk.")]
    removed_count: Annotated[int, Field(ge=0, description="Entries hidden from the gallery.")]
    indexed_bytes: Annotated[int, Field(ge=0, description="Sum of indexed file sizes.")]
    active_issue_count: Annotated[int, Field(ge=0, description="Active issues affecting this library.")]


class StorageHealthSnapshot(_HealthContract):
    id: Annotated[str, Field(description="Snapshot identifier.")]
    created_at: Annotated[datetime.datetime, Field(description="Snapshot capture time (UTC).")]
    available_libraries: Annotated[int, Field(ge=0, description="Number of currently available libraries.")]
    library_count: Annotated[int, Field(ge=0, description="Number of configured libraries.")]
    total_bytes: Annotated[int | None, Field(ge=0, description="Deduplicated capacity across distinct filesystems.")]
    used_bytes: Annotated[int | None, Field(ge=0, description="Deduplicated use across distinct filesystems.")]
    free_bytes: Annotated[int | None, Field(ge=0, description="Deduplicated free space across distinct filesystems.")]
    entry_count: Annotated[int, Field(ge=0, description="Total gallery entries.")]
    file_count: Annotated[int, Field(ge=0, description="Total file entries.")]
    missing_count: Annotated[int, Field(ge=0, description="Total missing entries.")]
    removed_count: Annotated[int, Field(ge=0, description="Total removed entries.")]
    indexed_bytes: Annotated[int, Field(ge=0, description="Total indexed file bytes.")]
    libraries: Annotated[list[LibraryHealth], Field(description="Per-library health details.")]


class HealthDashboard(_HealthContract):
    snapshot: Annotated[StorageHealthSnapshot, Field(description="Latest persisted health snapshot used for the dashboard.")]
    active_issues: Annotated[int, Field(ge=0, description="Currently active conflict count.")]
    ignored_issues: Annotated[int, Field(ge=0, description="Persisted ignored conflict count.")]
    duplicate_groups: Annotated[int, Field(ge=0, description="Currently active duplicate groups.")]
    issue_counts: Annotated[dict[GalleryIssueKind, int], Field(description="Active issue count grouped by type.")]
    metadata_entries: Annotated[int, Field(ge=0, description="Stored per-content-hash metadata records.")]
