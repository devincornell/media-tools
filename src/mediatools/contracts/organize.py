'''Rearranging the gallery, which only changes the database, and applying the result to the files on disk.'''
from __future__ import annotations

import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Paths = Annotated[list[str], Field(min_length=1, max_length=10_000, description="Gallery paths of files or folders.")]
ItemKind = Literal["folder", "video", "image", "other"]


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MoveItemsRequest(_Contract):
    '''Move items to another gallery folder. No file is moved on disk.'''

    paths: Paths
    dest: Annotated[str, Field(description="Gallery folder to move them into; it is made if it doesn't exist.")]


class ItemRename(_Contract):
    path: Annotated[str, Field(description="Gallery path of a file or folder.")]
    name: Annotated[str, Field(description="Its new name. A file keeps its extension.")]


class RenameItemsRequest(_Contract):
    '''Rename items in the gallery. No file is renamed on disk.'''

    renames: Annotated[list[ItemRename], Field(min_length=1, max_length=10_000, description="Applied in order.")]


class RemoveItemsRequest(_Contract):
    '''Take items out of the gallery. Their files stay on disk.'''

    paths: Paths


class RestoreItemsRequest(_Contract):
    '''Bring removed items back.'''

    ids: Annotated[list[str], Field(min_length=1, max_length=10_000, description="`id`s of removed items.")]


class CreateFolderRequest(_Contract):
    '''Make a gallery folder. No folder is made on disk until something is stored in it.'''

    path: Annotated[str, Field(description="Gallery path of the new folder; missing parents are made too.")]


class MovedItem(_Contract):
    old_path: Annotated[str, Field(description="Gallery path before.")]
    new_path: Annotated[str, Field(description="Gallery path now.")]
    renumbered: Annotated[bool, Field(description="Whether it got a number because its name was taken.")]


class MovedItems(_Contract):
    items: Annotated[list[MovedItem], Field(description="The items that were moved, without those that were there already.")]


class GalleryFolder(_Contract):
    path: Annotated[str, Field(description="Gallery path of the folder.")]


class GallerySubfolder(_Contract):
    name: Annotated[str, Field(description="Folder name.")]
    path: Annotated[str, Field(description="Gallery path of the folder.")]
    files: Annotated[int, Field(description="Files in it and in its subfolders.")]
    has_subfolders: Annotated[bool, Field(description="Whether it contains folders.")]


class GalleryFolderListing(_Contract):
    '''The subfolders of a gallery folder, for choosing one.'''

    path: Annotated[str, Field(description="Gallery path of the folder.")]
    parent: Annotated[str | None, Field(description="Gallery path of the containing folder, or null for a library.")]
    files: Annotated[int, Field(description="Files directly in it.")]
    folders: Annotated[list[GallerySubfolder], Field(description="Sorted by name.")]


class RemovedItem(_Contract):
    '''Something that was removed from the gallery and is still on disk.'''

    id: Annotated[str, Field(description="Pass it to restore the item.")]
    path: Annotated[str, Field(description="Gallery path it had, and returns to.")]
    kind: Annotated[ItemKind, Field(description="What it is.")]
    files: Annotated[int, Field(description="Number of files.")]
    size: Annotated[int, Field(description="Bytes on disk.")]
    removed_at: Annotated[datetime.datetime, Field(description="When it was removed (UTC).")]


class RemovedItems(_Contract):
    items: Annotated[list[RemovedItem], Field(description="Most recently removed first.")]


class RestoredItems(_Contract):
    paths: Annotated[list[str], Field(description="Gallery paths of the restored items.")]


class DiskMove(_Contract):
    source: Annotated[str, Field(description="Where the file is, as `<library>/<path on disk>`.")]
    target: Annotated[str, Field(description="Where it would go, which is its gallery path.")]
    size: Annotated[int, Field(description="Bytes.")]


class DiskDeletion(_Contract):
    path: Annotated[str, Field(description="The file, as `<library>/<path on disk>`.")]
    size: Annotated[int, Field(description="Bytes.")]


class DiskProblem(_Contract):
    path: Annotated[str, Field(description="Gallery path, or path on disk of a removed file.")]
    reason: Annotated[str, Field(description="Why its file would be left as it is.")]


class DiskPlan(_Contract):
    '''What applying the gallery to the disk would do right now. Lists are cut off; the totals are not.'''

    library: Annotated[str | None, Field(description="The only library this is about, or null for all.")]
    moves: Annotated[list[DiskMove], Field(description="Files to move or rename.")]
    move_count: Annotated[int, Field(description="Number of files to move or rename.")]
    copy_bytes: Annotated[int, Field(description="Bytes that go to another disk, which takes time and space there.")]
    new_folders: Annotated[int, Field(description="Folders to make.")]
    deletions: Annotated[list[DiskDeletion], Field(description="Removed files that would be deleted for good if that is requested.")]
    deletion_count: Annotated[int, Field(description="Number of removed files that can be deleted.")]
    deletion_bytes: Annotated[int, Field(description="Their size.")]
    problems: Annotated[list[DiskProblem], Field(description="Files that would be left as they are.")]
    problem_count: Annotated[int, Field(description="Number of such files.")]
    fingerprint: Annotated[str, Field(description="Identifies exactly this plan; required to carry it out.")]
