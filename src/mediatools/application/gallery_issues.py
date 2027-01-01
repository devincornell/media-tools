from __future__ import annotations

import asyncio
import builtins
import collections
import dataclasses
import datetime
import hashlib
import json
import os
import typing
from pathlib import Path

from ..contracts.gallery_issues import (
    ConflictScanResult,
    DuplicateGroup,
    DuplicateResolveResult,
    GalleryIssue,
    GalleryIssueList,
    GalleryIssueState,
)
from ..index_db import GalleryEntry
from .errors import GalleryConflictError, MediaFileNotFoundError
from .gallery_tree import GalleryTree


class GalleryIssueStore(typing.Protocol):
    async def get(self, issue_id: str) -> GalleryIssue | None: ...
    async def list(
        self, state: GalleryIssueState | None = None, limit: int = 500, offset: int = 0
    ) -> builtins.list[GalleryIssue]: ...
    async def count(self, state: GalleryIssueState | None = None) -> int: ...
    async def sync(self, issues: builtins.list[GalleryIssue], scanned_at: datetime.datetime) -> int: ...
    async def ignore(self, issue_id: str, ignored_at: datetime.datetime) -> GalleryIssue | None: ...
    async def resolve(
        self, issue_id: str, resolution: str, resolved_at: datetime.datetime
    ) -> GalleryIssue | None: ...


def _now() -> datetime.datetime:
    now = datetime.datetime.now(datetime.UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _digest(
    kind: str,
    entry_ids: list[str],
    paths: list[str],
    files: list[str],
    content_hash: str | None,
    scope: str | None = None,
) -> str:
    evidence = {
        "kind": kind,
        "entry_ids": sorted(entry_ids),
        "paths": sorted(paths),
        "files": sorted(files),
        "content_hash": content_hash,
        "scope": scope,
    }
    return hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()


def _issue(
    kind: typing.Literal["missing", "unavailable", "duplicate", "symlink"],
    summary: str,
    entries: list[GalleryEntry],
    at: datetime.datetime,
    content_hash: str | None = None,
    scope: str | None = None,
) -> GalleryIssue:
    ordered = sorted(entries, key=lambda entry: entry.id)
    entry_ids = [entry.id for entry in ordered]
    paths = [entry.path for entry in ordered] or ([scope] if scope is not None else [])
    files = [entry.file for entry in ordered if entry.file is not None]
    signature = _digest(kind, entry_ids, paths, files, content_hash, scope)
    return GalleryIssue(
        id=signature,
        kind=kind,
        state="active",
        summary=summary,
        entry_ids=entry_ids,
        paths=paths,
        files=files,
        size_bytes=sum(entry.size for entry in ordered),
        wasted_bytes=(
            sum(entry.size for entry in ordered) - max((entry.size for entry in ordered), default=0)
            if kind == "duplicate" else 0
        ),
        content_hash=content_hash,
        signature=signature,
        first_seen_at=at,
        updated_at=at,
        resolved_at=None,
        resolution=None,
    )


def _through_symlink(path: Path, root: Path) -> bool:
    if path.is_symlink():
        return True
    current = path.parent
    while current != root and current.is_relative_to(root):
        if current.is_symlink():
            return True
        current = current.parent
    return False


@dataclasses.dataclass(frozen=True)
class GalleryIssueService:
    tree: GalleryTree
    store: GalleryIssueStore

    async def scan(self) -> ConflictScanResult:
        at = _now()
        entries = await self.tree.store.everything()
        issues = await asyncio.to_thread(self._scan_entries, entries, at)
        resolved = await self.store.sync(issues, at)
        current = [
            issue for issue in await self.store.list(limit=10_000)
            if issue.state != "resolved"
        ]
        duplicates = [self._duplicate_group(issue) for issue in current if issue.kind == "duplicate" and issue.content_hash]
        return ConflictScanResult(
            scanned_at=at,
            scanned_entries=len(entries),
            active=sum(issue.state == "active" for issue in current),
            ignored=sum(issue.state == "ignored" for issue in current),
            resolved=resolved,
            issues=current,
            duplicate_groups=duplicates,
        )

    async def list(
        self, state: GalleryIssueState | None = None, limit: int = 500, offset: int = 0
    ) -> GalleryIssueList:
        bounded_limit = max(0, min(limit, 10_000))
        return GalleryIssueList(
            items=await self.store.list(state, bounded_limit, max(0, offset)),
            total=await self.store.count(state),
        )

    async def duplicate_groups(self) -> builtins.list[DuplicateGroup]:
        issues = await self.store.list("active", 10_000)
        return [
            self._duplicate_group(issue)
            for issue in issues
            if issue.kind == "duplicate" and issue.content_hash
        ]

    async def ignore(self, issue_id: str) -> GalleryIssue:
        issue = await self.store.ignore(issue_id, _now())
        if issue is None:
            raise MediaFileNotFoundError(f"Gallery issue not found or already resolved: {issue_id}")
        return issue

    async def resolve(self, issue_id: str, resolution: str = "Resolved manually.") -> GalleryIssue:
        issue = await self.store.resolve(issue_id, resolution, _now())
        if issue is None:
            raise MediaFileNotFoundError(f"Gallery issue not found or already resolved: {issue_id}")
        return issue

    async def resolve_duplicate(
        self, issue_id: str, keep_entry_id: str
    ) -> DuplicateResolveResult:
        issue = await self._get_active(issue_id)
        if issue.kind != "duplicate" or issue.content_hash is None:
            raise GalleryConflictError("Only duplicate issues can be resolved by choosing an entry.")
        if keep_entry_id not in issue.entry_ids:
            raise GalleryConflictError("The kept entry is not part of this duplicate group.")

        current = await self.tree.store.everything()
        by_id = {entry.id: entry for entry in current}
        involved = [by_id.get(entry_id) for entry_id in issue.entry_ids]
        if any(entry is None for entry in involved):
            raise GalleryConflictError("The duplicate group changed; scan conflicts again first.")
        present = typing.cast(builtins.list[GalleryEntry], involved)
        expected_signature = _digest(
            "duplicate",
            [entry.id for entry in present if entry.visible and entry.hash == issue.content_hash],
            [entry.path for entry in present if entry.visible and entry.hash == issue.content_hash],
            [entry.file for entry in present if entry.visible and entry.hash == issue.content_hash and entry.file],
            issue.content_hash,
        )
        if expected_signature != issue.signature:
            raise GalleryConflictError("The duplicate group changed; scan conflicts again first.")

        removed = [entry for entry in present if entry.id != keep_entry_id]
        await self.tree.remove([entry.path for entry in removed])
        resolved = await self.store.resolve(
            issue_id,
            f"Kept gallery entry {keep_entry_id}; removed {len(removed)} duplicate gallery entries without deleting files.",
            _now(),
        )
        if resolved is None:
            raise GalleryConflictError("The duplicate issue changed while it was being resolved.")
        return DuplicateResolveResult(
            issue=resolved,
            kept_entry_id=keep_entry_id,
            removed_entry_ids=[entry.id for entry in removed],
            removed_paths=[entry.path for entry in removed],
        )

    def _scan_entries(
        self, entries: builtins.list[GalleryEntry], at: datetime.datetime
    ) -> builtins.list[GalleryIssue]:
        issues: builtins.list[GalleryIssue] = []
        unavailable: dict[str, builtins.list[GalleryEntry]] = collections.defaultdict(list)
        duplicates: dict[str, builtins.list[GalleryEntry]] = collections.defaultdict(list)
        unavailable_roots = {
            library.name: library.path
            for library in self.tree.libraries.items
            if not library.path.is_dir()
        }
        for name in unavailable_roots:
            unavailable[name] = []

        for entry in entries:
            affected_libraries = {
                name for name, root in unavailable_roots.items()
                if entry.path.partition("/")[0] == name
                or any(
                    Path(location).is_relative_to(root)
                    for location in [entry.file, *entry.dirs]
                    if location is not None
                )
            }
            if affected_libraries:
                for name in affected_libraries:
                    unavailable[name].append(entry)
                continue
            if entry.missing_since is not None:
                issues.append(_issue(
                    "missing", f"{entry.path} is marked missing by a scan.", [entry], at,
                ))
                continue
            if entry.file is not None:
                path = Path(entry.file)
                if not os.path.lexists(path):
                    issues.append(_issue("missing", f"{entry.path} is not present on disk.", [entry], at))
                    continue
                disk_library = self.tree.libraries.find(path)
                if disk_library is not None and _through_symlink(path, disk_library.path):
                    issues.append(_issue("symlink", f"{entry.path} is reached through a symbolic link.", [entry], at))
                if entry.visible and entry.hash:
                    duplicates[entry.hash].append(entry)

        for name, affected in unavailable.items():
            library = self.tree.libraries.get(name)
            assert library is not None
            issues.append(_issue(
                "unavailable",
                f"Library {name!r} is unavailable at {library.path}.",
                affected,
                at,
                scope=name,
            ))
        for content_hash, group in duplicates.items():
            if len(group) > 1:
                paths = ", ".join(sorted(entry.path for entry in group))
                issues.append(_issue(
                    "duplicate",
                    f"Content hash {content_hash[:12]} appears at {len(group)} gallery paths: {paths}.",
                    group,
                    at,
                    content_hash,
                ))
        issues.extend(self._scan_unindexed(entries, at, unavailable_roots))
        return issues

    def _scan_unindexed(
        self,
        entries: builtins.list[GalleryEntry],
        at: datetime.datetime,
        unavailable_roots: dict[str, Path],
    ) -> builtins.list[GalleryIssue]:
        known = {
            str(Path(entry.file)) for entry in entries
            if entry.file is not None
        }
        issues: builtins.list[GalleryIssue] = []
        for library in self.tree.libraries.items:
            if library.name in unavailable_roots:
                continue
            found: list[str] = []
            for current, dir_names, file_names in os.walk(library.path, followlinks=False):
                dir_names[:] = [
                    name for name in dir_names
                    if not (Path(current) / name).is_symlink()
                ]
                for name in file_names:
                    path = str(Path(current) / name)
                    if path not in known:
                        found.append(path)
            if found:
                found.sort()
                files = found[:5_000]
                signature = _digest("unindexed", [], [library.name], found, None, library.name)
                issues.append(GalleryIssue(
                    id=signature,
                    kind="unindexed",
                    state="active",
                    summary=(
                        f"{len(found):,} file(s) in library {library.name!r} are on disk but not in the gallery index."
                    ),
                    entry_ids=[],
                    paths=[library.name],
                    files=files,
                    content_hash=None,
                    signature=signature,
                    first_seen_at=at,
                    updated_at=at,
                    resolved_at=None,
                    resolution=None,
                ))
        return issues

    async def _get_active(self, issue_id: str) -> GalleryIssue:
        issue = await self.store.get(issue_id)
        if issue is None:
            raise MediaFileNotFoundError(f"Gallery issue not found: {issue_id}")
        if issue.state == "resolved":
            raise GalleryConflictError("This gallery issue is already resolved.")
        return issue

    @staticmethod
    def _duplicate_group(issue: GalleryIssue) -> DuplicateGroup:
        assert issue.content_hash is not None
        return DuplicateGroup(
            issue_id=issue.id,
            content_hash=issue.content_hash,
            entry_ids=issue.entry_ids,
            paths=issue.paths,
            files=issue.files,
            size_bytes=issue.size_bytes,
            wasted_bytes=issue.wasted_bytes,
        )
