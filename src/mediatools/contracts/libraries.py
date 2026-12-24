from __future__ import annotations

import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LibraryView(_Contract):
    '''One library: a folder on the server whose media is indexed and browsable.'''

    name: Annotated[str, Field(description="Unique name; the first component of every path in this library.")]
    path: Annotated[str, Field(description="Absolute path of the library's folder.")]
    available: Annotated[bool, Field(description="Whether the folder can be read right now (false e.g. for an unplugged drive).")]
    created_at: Annotated[datetime.datetime, Field(description="When the library was added (UTC).")]
    folders: Annotated[int, Field(description="Indexed folders.")]
    videos: Annotated[int, Field(description="Indexed videos.")]
    images: Annotated[int, Field(description="Indexed images.")]
    size: Annotated[int, Field(description="Bytes of all indexed files.")]


class LibraryList(_Contract):
    items: Annotated[list[LibraryView], Field(description="Libraries sorted by name.")]
    allowed_roots: Annotated[list[str], Field(description="Folders that new libraries must be inside of (or equal to). Empty when none can be added.")]


class LibraryAddRequest(_Contract):
    '''Register an existing folder as a library. Nothing in the folder is changed.'''

    path: Annotated[str, Field(min_length=1, max_length=4096, description="Absolute path of an existing folder inside one of the allowed roots; must not overlap another library.")]
    name: Annotated[str | None, Field(description="Library name: letters, digits, spaces and `_ - . ( )`, at most 64 characters. Defaults to one derived from the folder name.")] = None
    scan: Annotated[bool, Field(description="Queue a rescan that indexes the library.")] = True
    thumbnails: Annotated[bool, Field(description="Also queue a thumbnails job.")] = False


class LibraryAdded(_Contract):
    library: Annotated[LibraryView, Field(description="The new library.")]
    job_ids: Annotated[list[str], Field(description="Jobs queued to index it.")]


class LibraryRemoved(_Contract):
    '''Result of removing a library from the index. Its files are left as they were.'''

    name: Annotated[str, Field(description="Name of the removed library.")]
    path: Annotated[str, Field(description="Folder it pointed to, which still exists unchanged.")]
    folders_removed: Annotated[int, Field(description="Folders dropped from the index.")]
