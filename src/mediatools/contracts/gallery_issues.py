from __future__ import annotations

import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

GalleryIssueKind = Literal["missing", "unavailable", "duplicate", "symlink", "unindexed"]
GalleryIssueState = Literal["active", "ignored", "resolved"]


class _IssueContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class GalleryIssue(_IssueContract):
    id: Annotated[str, Field(description="Stable issue identifier derived from its current evidence.")]
    kind: Annotated[GalleryIssueKind, Field(description="Type of storage or gallery inconsistency.")]
    state: Annotated[GalleryIssueState, Field(description="Current handling state.")]
    summary: Annotated[str, Field(description="Short human-readable issue description.")]
    entry_ids: Annotated[list[str], Field(description="Gallery entries involved in this issue.")]
    paths: Annotated[list[str], Field(description="Gallery paths involved in this issue.")]
    files: Annotated[list[str], Field(description="Absolute disk paths involved in this issue.")]
    size_bytes: Annotated[int, Field(ge=0, description="Combined indexed bytes represented by the evidence.")] = 0
    wasted_bytes: Annotated[
        int, Field(ge=0, description="Estimated duplicate bytes beyond one retained copy.")
    ] = 0
    content_hash: Annotated[str | None, Field(description="Shared content hash for duplicate issues.")]
    signature: Annotated[str, Field(description="Digest of the issue evidence used for comparison.")]
    first_seen_at: Annotated[datetime.datetime, Field(description="When this issue was first detected (UTC).")]
    updated_at: Annotated[datetime.datetime, Field(description="When the issue or its state last changed (UTC).")]
    resolved_at: Annotated[datetime.datetime | None, Field(description="When the issue disappeared or was resolved.")]
    resolution: Annotated[str | None, Field(description="How the issue was resolved.")]


class GalleryIssueList(_IssueContract):
    items: Annotated[list[GalleryIssue], Field(description="Matching persisted gallery issues.")]
    total: Annotated[int, Field(ge=0, description="Total matching persisted issues.")]


class DuplicateGroup(_IssueContract):
    issue_id: Annotated[str, Field(description="Persisted duplicate issue identifier.")]
    content_hash: Annotated[str, Field(description="Hash shared by every entry in the group.")]
    entry_ids: Annotated[list[str], Field(min_length=2, description="Entries that share the content hash.")]
    paths: Annotated[list[str], Field(min_length=2, description="Gallery paths in the duplicate group.")]
    files: Annotated[list[str], Field(description="Disk files represented by the group.")]
    size_bytes: Annotated[int, Field(ge=0, description="Combined size of the duplicate copies.")]
    wasted_bytes: Annotated[int, Field(ge=0, description="Bytes that could be retained by only one physical copy.")]


class ConflictScanResult(_IssueContract):
    scanned_at: Annotated[datetime.datetime, Field(description="When the complete gallery tree was scanned (UTC).")]
    scanned_entries: Annotated[int, Field(ge=0, description="Number of gallery entries inspected.")]
    active: Annotated[int, Field(ge=0, description="Active issues after the scan.")]
    ignored: Annotated[int, Field(ge=0, description="Persisted issues intentionally ignored.")]
    resolved: Annotated[int, Field(ge=0, description="Previously present issues resolved by this scan.")]
    issues: Annotated[list[GalleryIssue], Field(description="Current active and ignored issues.")]
    duplicate_groups: Annotated[list[DuplicateGroup], Field(description="Current duplicate groups.")]


class DuplicateResolveResult(_IssueContract):
    issue: Annotated[GalleryIssue, Field(description="The duplicate issue after resolution.")]
    kept_entry_id: Annotated[str, Field(description="Entry retained in the gallery.")]
    removed_entry_ids: Annotated[list[str], Field(description="Other gallery entries removed from view; files were not deleted.")]
    removed_paths: Annotated[list[str], Field(description="Gallery paths removed from view.")]


class GalleryIssueResolveRequest(_IssueContract):
    resolution: Annotated[
        str, Field(default="Resolved manually.", min_length=1, max_length=2_000, description="Resolution note.")
    ]


class DuplicateResolveRequest(_IssueContract):
    keep_entry_id: Annotated[
        str, Field(min_length=1, description="Stable entry identifier to retain in the gallery.")
    ]
