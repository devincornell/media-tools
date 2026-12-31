from __future__ import annotations

import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .gallery import VideoSummary

MAX_PLAYLIST_ITEMS = 10_000

PlaylistName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2_000)]
Paths = Annotated[list[str], Field(max_length=MAX_PLAYLIST_ITEMS, description="Gallery paths of videos, or of folders to add every video beneath them, in the order to add them.")]
Hashes = Annotated[list[str], Field(max_length=MAX_PLAYLIST_ITEMS)]


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PlaylistSummary(_Contract):
    '''A playlist without its videos.'''

    id: Annotated[str, Field(description="Playlist ID; also the `/playlists/{id}` URL suffix.")]
    name: Annotated[str, Field(description="Unique name (ignoring case).")]
    description: Annotated[str, Field(description="Free text, possibly empty.")]
    num_videos: Annotated[int, Field(description="Number of videos, including ones that are currently unavailable.")]
    duration: Annotated[float, Field(description="Total length in seconds of the videos whose length is known.")]
    cover_hashes: Annotated[list[str], Field(description="Hashes of the first (up to four) videos that have a thumbnail.")]
    created_at: Annotated[datetime.datetime, Field(description="When the playlist was created (UTC).")]
    updated_at: Annotated[datetime.datetime, Field(description="When the playlist was last changed (UTC).")]
    contains: Annotated[bool | None, Field(description="Whether it has the video asked about; null if none was.")] = None


class PlaylistList(_Contract):
    items: Annotated[list[PlaylistSummary], Field(description="Playlists, most recently changed first.")]


class PlaylistItem(_Contract):
    '''One video of a playlist.'''

    hash: Annotated[str, Field(description="Index hash of the video; identifies the item within the playlist.")]
    path: Annotated[str, Field(description="Gallery path, or the last known one if the video is unavailable.")]
    added_at: Annotated[datetime.datetime, Field(description="When the video was added (UTC).")]
    video: Annotated[VideoSummary | None, Field(description="The video, or null if it is not in any library at the moment (deleted, or its library was removed).")]


class PlaylistView(_Contract):
    '''A playlist with its videos in playback order.'''

    id: Annotated[str, Field(description="Playlist ID.")]
    name: Annotated[str, Field(description="Unique name (ignoring case).")]
    description: Annotated[str, Field(description="Free text, possibly empty.")]
    created_at: Annotated[datetime.datetime, Field(description="When the playlist was created (UTC).")]
    updated_at: Annotated[datetime.datetime, Field(description="When the playlist was last changed (UTC).")]
    items: Annotated[list[PlaylistItem], Field(description="Videos in playback order.")]


class PlaylistCreateRequest(_Contract):
    name: Annotated[PlaylistName, Field(description="Name that no other playlist has.")]
    description: Annotated[Description, Field(description="Optional free text.")] = ""
    paths: Paths = []


class PlaylistUpdateRequest(_Contract):
    '''Omitted fields are left as they are.'''

    name: Annotated[PlaylistName | None, Field(description="New name.")] = None
    description: Annotated[Description | None, Field(description="New description.")] = None


class PlaylistAddRequest(_Contract):
    paths: Annotated[Paths, Field(min_length=1)]


class PlaylistAdded(_Contract):
    playlist: Annotated[PlaylistSummary, Field(description="The playlist after the change.")]
    added: Annotated[int, Field(description="Videos appended to the end.")]
    already_present: Annotated[int, Field(description="Videos that were in the playlist before, which keep their position.")]


class PlaylistRemoveRequest(_Contract):
    hashes: Annotated[Hashes, Field(min_length=1, description="Hashes of the items to remove; ones that aren't in the playlist are ignored.")]


class PlaylistOrderRequest(_Contract):
    hashes: Annotated[Hashes, Field(description="Item hashes in the new order. Items left out (such as ones added meanwhile) follow in their current order; unknown hashes are ignored.")]
