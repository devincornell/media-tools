from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from mediatools.application.gallery_tree import Relocated, Removal
from mediatools.contracts import (
    ApplyLayoutRequest,
    CreateFolderRequest,
    DiskPlan,
    ErrorResponse,
    GalleryFolder,
    GalleryFolderListing,
    JobAccepted,
    MovedItem,
    MovedItems,
    MoveItemsRequest,
    RemovedItem,
    RemovedItems,
    RemoveItemsRequest,
    RenameItemsRequest,
    RestoredItems,
    RestoreItemsRequest,
)

from ..dependencies import DiskLayoutDep, GalleryDep, GalleryTreeDep, MediaJobsDep

router = APIRouter(tags=["organize"])

_ERRORS: dict[int | str, dict[str, Any]] = {code: {"model": ErrorResponse} for code in (404, 409, 422)}


def _moved(items: list[Relocated]) -> MovedItems:
    return MovedItems(items=[MovedItem(old_path=m.old, new_path=m.new, renumbered=m.new != m.wanted) for m in items])


def _removed(items: list[Removal]) -> RemovedItems:
    return RemovedItems(items=[
        RemovedItem(id=r.id, path=r.path, kind=r.kind, files=r.files, size=r.size, removed_at=r.removed_at) for r in items
    ])


@router.post("/api/gallery/move", responses=_ERRORS)
async def move_items(body: MoveItemsRequest, tree: GalleryTreeDep) -> MovedItems:
    '''Move files and folders in the gallery. The files stay where they are on disk.'''
    return _moved(await tree.move(body.paths, body.dest))


@router.post("/api/gallery/rename", responses=_ERRORS)
async def rename_items(body: RenameItemsRequest, tree: GalleryTreeDep) -> MovedItems:
    '''Rename files and folders in the gallery. The files keep their names on disk.'''
    return _moved([await tree.rename(r.path, r.name) for r in body.renames])


@router.post("/api/gallery/folders", status_code=201, responses=_ERRORS)
async def create_folder(body: CreateFolderRequest, tree: GalleryTreeDep) -> GalleryFolder:
    '''Make an empty folder in the gallery.'''
    return GalleryFolder(path=await tree.create_folder(body.path))


@router.get("/api/gallery/folders", responses={404: {"model": ErrorResponse}})
async def list_subfolders(gallery: GalleryDep, path: Annotated[str, Query(description="Gallery folder or library.")]) -> GalleryFolderListing:
    '''The folders in a gallery folder.'''
    return await gallery.subfolders(path)


@router.post("/api/gallery/remove", responses=_ERRORS)
async def remove_items(body: RemoveItemsRequest, tree: GalleryTreeDep) -> RemovedItems:
    '''Take files and folders out of the gallery. Nothing is deleted on disk, and they can be restored.'''
    return _removed(await tree.remove(body.paths))


@router.get("/api/gallery/removed")
async def list_removed(tree: GalleryTreeDep) -> RemovedItems:
    '''What was removed from the gallery and is still on disk.'''
    return _removed(await tree.removals())


@router.post("/api/gallery/restore", responses=_ERRORS)
async def restore_items(body: RestoreItemsRequest, tree: GalleryTreeDep) -> RestoredItems:
    '''Bring removed items back.'''
    return RestoredItems(paths=await tree.restore(body.ids))


@router.get("/api/layout", responses={404: {"model": ErrorResponse}})
async def disk_plan(
    layout: DiskLayoutDep,
    library: Annotated[str | None, Query(description="Only this library; all by default.")] = None,
    delete_removed: Annotated[bool, Query(description="Plan for removed files to be deleted, which frees their places.")] = False,
) -> DiskPlan:
    '''What applying the gallery to the disk would do. Changes nothing.'''
    return await layout.plan(library, delete_removed)


@router.post("/api/jobs/apply-layout", status_code=202, responses=_ERRORS)
async def submit_apply_layout(body: ApplyLayoutRequest, jobs: MediaJobsDep) -> JobAccepted:
    '''Move the files on disk to where they are in the gallery, exactly as reviewed with `GET /api/layout`.'''
    job = await jobs.submit(body)
    return JobAccepted(job_id=job.id, status=job.status.value, status_url=f"/v1/jobs/{job.id}")
