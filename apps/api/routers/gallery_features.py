from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request

from mediatools.contracts import (
    ConflictScanResult,
    ContentMetadata,
    ContentMetadataUpdate,
    ContentWatchUpdate,
    DuplicateResolveRequest,
    DuplicateResolveResult,
    GalleryHistoryPage,
    GalleryIssue,
    GalleryIssueList,
    GalleryIssueResolveRequest,
    GalleryIssueState,
    GalleryRollbackResult,
    HealthDashboard,
)

from ..dependencies import (
    ContentMetadataDep,
    GalleryHistoryDep,
    GalleryIssuesDep,
    LibraryHealthDep,
)

router = APIRouter(tags=["gallery intelligence"])


@router.get("/api/gallery/history")
async def gallery_history(
    history: GalleryHistoryDep,
    limit: Annotated[int, Query(ge=1, le=1_000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> GalleryHistoryPage:
    return await history.history(limit, offset)


@router.post("/api/gallery/history/{history_id}/rollback")
async def rollback_gallery(history_id: str, history: GalleryHistoryDep) -> GalleryRollbackResult:
    return await history.rollback(history_id)


@router.get("/api/gallery/issues")
async def gallery_issues(
    issues: GalleryIssuesDep,
    state: Annotated[GalleryIssueState | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=10_000)] = 500,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> GalleryIssueList:
    return await issues.list(state, limit, offset)


@router.post("/api/gallery/issues/scan")
async def scan_gallery_issues(issues: GalleryIssuesDep) -> ConflictScanResult:
    return await issues.scan()


@router.post("/api/gallery/issues/{issue_id}/ignore")
async def ignore_gallery_issue(issue_id: str, issues: GalleryIssuesDep) -> GalleryIssue:
    return await issues.ignore(issue_id)


@router.post("/api/gallery/issues/{issue_id}/resolve")
async def resolve_gallery_issue(
    issue_id: str, body: GalleryIssueResolveRequest, issues: GalleryIssuesDep,
) -> GalleryIssue:
    return await issues.resolve(issue_id, body.resolution)


@router.post("/api/gallery/duplicates/{issue_id}/resolve")
async def resolve_duplicate(
    issue_id: str,
    body: DuplicateResolveRequest,
    request: Request,
    issues: GalleryIssuesDep,
    history: GalleryHistoryDep,
) -> DuplicateResolveResult:
    principal = getattr(request.state, "principal", None)
    actor = principal.username if principal is not None else "local"
    actor_id = principal.id if principal is not None else None
    result, _ = await history.record_change(
        "resolve_duplicate",
        lambda: issues.resolve_duplicate(issue_id, body.keep_entry_id),
        f"Resolved duplicate issue {issue_id}, keeping {body.keep_entry_id}.",
        actor=actor,
        actor_id=actor_id,
    )
    return result


@router.get("/api/health")
async def library_health_dashboard(
    health: LibraryHealthDep,
    refresh: Annotated[bool, Query()] = False,
) -> HealthDashboard:
    return await health.dashboard(refresh)


@router.get("/api/media-metadata/{content_hash}")
async def get_content_metadata(content_hash: str, metadata: ContentMetadataDep) -> ContentMetadata:
    return await metadata.get(content_hash)


@router.patch("/api/media-metadata/{content_hash}")
async def update_content_metadata(
    content_hash: str,
    body: ContentMetadataUpdate,
    metadata: ContentMetadataDep,
    expected_revision: Annotated[int | None, Query(ge=1)] = None,
) -> ContentMetadata:
    return await metadata.update(content_hash, body, expected_revision)


@router.post("/api/media-metadata/{content_hash}/watch")
async def update_content_watch(
    content_hash: str, body: ContentWatchUpdate, metadata: ContentMetadataDep,
) -> ContentMetadata:
    return await metadata.update_watch(content_hash, body)
