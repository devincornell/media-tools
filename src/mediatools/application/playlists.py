from __future__ import annotations

import asyncio
import dataclasses
import datetime
import typing
import uuid
from collections.abc import Callable, Collection, Iterable
from pathlib import Path
from urllib.parse import quote

from ..contracts import VideoSummary
from ..contracts.playlists import (
    MAX_PLAYLIST_ITEMS,
    PlaylistAdded,
    PlaylistAddRequest,
    PlaylistCreateRequest,
    PlaylistItem,
    PlaylistList,
    PlaylistOrderRequest,
    PlaylistRemoveRequest,
    PlaylistSummary,
    PlaylistUpdateRequest,
    PlaylistView,
)
from ..index_db import (
    PlaylistItemRecord,
    PlaylistNameTakenError,
    PlaylistRecord,
)
from ..index_db.mediadir_index_collection import IndexVideoFile
from .errors import (
    MediaFileNotFoundError,
    PathOutsideRootError,
    PlaylistConflictError,
    PlaylistNotFoundError,
    PlaylistTooLongError,
)
from .gallery import VideoLocator, videos_at
from .libraries import Libraries

COVER_THUMBS = 4
_ATTEMPTS = 10


class PlaylistStore(typing.Protocol):
    async def list_all(self) -> list[PlaylistRecord]: ...
    async def get(self, playlist_id: str) -> PlaylistRecord | None: ...
    async def insert(self, record: PlaylistRecord) -> None: ...
    async def replace(self, record: PlaylistRecord, expected_revision: int) -> bool: ...
    async def delete(self, playlist_id: str) -> bool: ...


class PlaylistVideoLocator(VideoLocator, typing.Protocol):
    async def find_videos_by_hash(self, file_hashes: Collection[str]) -> list[IndexVideoFile]: ...


class DurationReader(typing.Protocol):
    async def durations(self, file_hashes: Collection[str]) -> dict[str, float]: ...


class VideoSummarizer(typing.Protocol):
    async def video_summaries(self, files: Collection[IndexVideoFile]) -> dict[str, VideoSummary]: ...
    def has_thumb(self, file_hash: str) -> bool: ...


Change = Callable[[PlaylistRecord], dict[str, typing.Any]]


@dataclasses.dataclass(frozen=True)
class PlaylistService:
    '''Ordered lists of videos to play through.

    Items are identified by index hash, so they follow a video when it is moved or renamed. If a file is changed in
    place (e.g. by embedding a transcript), which gives it another hash, its item follows the path instead.
    Videos that can't be found stay in the playlist as unavailable: their library may be added back later.
    '''

    libraries: Libraries
    store: PlaylistStore
    dirs: PlaylistVideoLocator
    videos: DurationReader
    gallery: VideoSummarizer

    async def list_all(self, contains: str | None = None) -> PlaylistList:
        '''All playlists; with `contains`, also whether each one has the video with that hash.'''
        records = await self.store.list_all()
        return PlaylistList(items=await self._summaries(records, contains))

    async def get(self, playlist_id: str) -> PlaylistView:
        record = await self._record(playlist_id)
        files = await self._locate(record.items)
        record = await self._follow(record, files)
        files = {f.file_hash: f for f in files.values()}
        summaries = await self.gallery.video_summaries(files.values())
        return PlaylistView(
            id=record.id,
            name=record.name,
            description=record.description,
            created_at=record.created_at,
            updated_at=record.updated_at,
            items=[
                PlaylistItem(hash=i.hash, path=i.path, added_at=i.added_at, video=summaries.get(i.hash))
                for i in record.items
            ],
        )

    async def create(self, request: PlaylistCreateRequest) -> PlaylistSummary:
        items = _records(await self._expand(request.paths)) if request.paths else []
        return await self._insert(request.name, request.description, _limited(request.name, items))

    async def duplicate(self, playlist_id: str) -> PlaylistSummary:
        source = await self._record(playlist_id)
        taken = {r.name_key for r in await self.store.list_all()}
        n = 1
        while True:
            suffix = " (copy)" if n == 1 else f" (copy {n})"
            name = source.name[:120 - len(suffix)] + suffix
            if _name_key(name) not in taken:
                return await self._insert(name, source.description, source.items)
            n += 1

    async def update(self, playlist_id: str, request: PlaylistUpdateRequest) -> PlaylistSummary:
        changes: dict[str, typing.Any] = {}
        if request.name is not None:
            changes |= {"name": request.name, "name_key": _name_key(request.name)}
        if request.description is not None:
            changes["description"] = request.description
        return await self._summary(await self._edit(playlist_id, lambda _: changes))

    async def delete(self, playlist_id: str) -> None:
        if not await self.store.delete(playlist_id):
            raise PlaylistNotFoundError(f"Playlist not found: {playlist_id}")

    async def add(self, playlist_id: str, request: PlaylistAddRequest) -> PlaylistAdded:
        '''Append videos that aren't in the playlist yet.'''
        await self._record(playlist_id)
        wanted = _records(await self._expand(request.paths))
        added = 0

        def change(record: PlaylistRecord) -> dict[str, typing.Any]:
            nonlocal added
            present = {i.hash for i in record.items}
            new = [i for i in wanted if i.hash not in present]
            added = len(new)
            return {"items": _limited(record.name, [*record.items, *new])} if new else {}

        record = await self._edit(playlist_id, change)
        return PlaylistAdded(
            playlist=await self._summary(record), added=added, already_present=len(wanted) - added,
        )

    async def remove(self, playlist_id: str, request: PlaylistRemoveRequest) -> PlaylistSummary:
        gone = set(request.hashes)
        return await self._summary(await self._edit(
            playlist_id, lambda record: {"items": [i for i in record.items if i.hash not in gone]},
        ))

    async def reorder(self, playlist_id: str, request: PlaylistOrderRequest) -> PlaylistSummary:
        '''Rearrange items without ever losing or restoring any, whatever changed since the client loaded them.'''
        position = {h: n for n, h in reversed(list(enumerate(request.hashes)))}
        return await self._summary(await self._edit(
            playlist_id,
            lambda record: {"items": sorted(record.items, key=lambda i: position.get(i.hash, len(request.hashes)))},
        ))

    async def export_m3u(self, playlist_id: str, base_url: str) -> tuple[str, str]:
        '''The playlist's name and its available videos as an extended M3U with absolute URLs.'''
        playlist = await self.get(playlist_id)
        lines = ["#EXTM3U", f"#PLAYLIST:{_one_line(playlist.name)}"]
        for video in (i.video for i in playlist.items):
            if video is not None:
                lines += [
                    f"#EXTINF:{round(video.duration)},{_one_line(video.vid_title)}",
                    f"{base_url.rstrip('/')}/video/{quote(video.vid_path_rel)}",
                ]
        return playlist.name, "\n".join(lines) + "\n"

    # ------------------------------------------------------------ Storage

    async def _record(self, playlist_id: str) -> PlaylistRecord:
        record = await self.store.get(playlist_id)
        if record is None:
            raise PlaylistNotFoundError(f"Playlist not found: {playlist_id}")
        return record

    async def _insert(self, name: str, description: str, items: list[PlaylistItemRecord]) -> PlaylistSummary:
        now = datetime.datetime.now(datetime.UTC)
        record = PlaylistRecord(
            id=uuid.uuid4().hex, name=name, name_key=_name_key(name), description=description, items=items,
            created_at=now, updated_at=now,
        )
        try:
            await self.store.insert(record)
        except PlaylistNameTakenError as e:
            raise PlaylistConflictError(f"There is already a playlist named {name!r}.") from e
        return await self._summary(record)

    async def _edit(self, playlist_id: str, change: Change) -> PlaylistRecord:
        '''Apply `change` to the latest version, again if someone else changed the playlist at the same time.'''
        for _ in range(_ATTEMPTS):
            record = await self._record(playlist_id)
            changes = change(record)
            if all(getattr(record, field) == value for field, value in changes.items()):
                return record
            updated = record.model_copy(update={
                **changes, "revision": record.revision + 1, "updated_at": datetime.datetime.now(datetime.UTC),
            })
            try:
                if await self.store.replace(updated, record.revision):
                    return updated
            except PlaylistNameTakenError as e:
                raise PlaylistConflictError(f"There is already a playlist named {updated.name!r}.") from e
        raise PlaylistConflictError("The playlist is being changed by someone else. Try again.")

    # ------------------------------------------------------------ Finding videos

    async def _expand(self, paths: Iterable[str]) -> dict[str, IndexVideoFile]:
        '''The videos at the given gallery paths, by hash, with each folder replaced by the videos beneath it.'''
        found = await videos_at(self.libraries, self.dirs, paths)
        # Files that couldn't be probed are in the folder index but can't be played, and the gallery hides them too.
        playable = await self.videos.durations({f.file_hash for _, files in found for f in files})
        result: dict[str, IndexVideoFile] = {}
        for rel, files in found:
            usable = [f for f in files if f.file_hash in playable]
            if not usable:
                raise MediaFileNotFoundError(f"There are no indexed videos at {rel}. It may have been moved or deleted.")
            for f in usable:
                result.setdefault(f.file_hash, f)
        # Gallery paths, not absolute ones, are stored.
        return {h: f.model_copy(update={"path_str": self.libraries.rel(f.path)}) for h, f in result.items()}

    async def _locate(self, items: Collection[PlaylistItemRecord]) -> dict[str, IndexVideoFile]:
        '''Where each item's video is now, by the item's hash. Unavailable videos are left out.'''
        places: dict[str, Path] = {}
        for item in items:
            try:
                places[item.hash] = self.libraries.resolve(item.path)
            except PathOutsideRootError:  # its library was removed
                continue
        at_path = {f.path: f for f in await self.dirs.videos_in({p.parent for p in places.values()})}
        found = {h: at_path[p] for h, p in places.items() if p in at_path and at_path[p].file_hash == h}
        if missing := {i.hash for i in items} - found.keys():
            for file in sorted(await self.dirs.find_videos_by_hash(missing), key=lambda f: f.path_str):
                if self.libraries.find(file.path) is not None:
                    found.setdefault(file.file_hash, file)
            for file_hash in missing - found.keys():
                if (path := places.get(file_hash)) in at_path:
                    found[file_hash] = at_path[path]
        return found

    async def _follow(self, record: PlaylistRecord, files: dict[str, IndexVideoFile]) -> PlaylistRecord:
        '''Remember the current hash and path of videos that were moved or changed since the playlist was last read.'''
        items: dict[str, PlaylistItemRecord] = {}
        for item in record.items:
            if (file := files.get(item.hash)) is not None:
                item = item.model_copy(update={"hash": file.file_hash, "path": self.libraries.rel(file.path)})
            items.setdefault(item.hash, item)
        current = list(items.values())
        if current == record.items:
            return record
        updated = record.model_copy(update={"items": current, "revision": record.revision + 1})
        # If someone else changed the playlist in between, the next read catches up.
        await self.store.replace(updated, record.revision)
        return updated

    # ------------------------------------------------------------ Summaries

    async def _summary(self, record: PlaylistRecord) -> PlaylistSummary:
        return (await self._summaries([record]))[0]

    async def _summaries(
        self, records: Collection[PlaylistRecord], contains: str | None = None,
    ) -> list[PlaylistSummary]:
        durations = await self.videos.durations({i.hash for r in records for i in r.items})
        covers = await asyncio.to_thread(lambda: [self._cover(r) for r in records])
        return [
            PlaylistSummary(
                id=r.id,
                name=r.name,
                description=r.description,
                num_videos=len(r.items),
                duration=sum(durations.get(i.hash, 0.0) for i in r.items),
                cover_hashes=cover,
                created_at=r.created_at,
                updated_at=r.updated_at,
                contains=None if contains is None else any(i.hash == contains for i in r.items),
            )
            for r, cover in zip(records, covers)
        ]

    def _cover(self, record: PlaylistRecord) -> list[str]:
        hashes = (i.hash for i in record.items if self.gallery.has_thumb(i.hash))
        return [h for _, h in zip(range(COVER_THUMBS), hashes)]


def _name_key(name: str) -> str:
    return name.casefold()


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _records(files: dict[str, IndexVideoFile]) -> list[PlaylistItemRecord]:
    now = datetime.datetime.now(datetime.UTC)
    return [PlaylistItemRecord(hash=h, path=f.path_str, added_at=now) for h, f in files.items()]


def _limited(name: str, items: list[PlaylistItemRecord]) -> list[PlaylistItemRecord]:
    if len(items) > MAX_PLAYLIST_ITEMS:
        raise PlaylistTooLongError(
            f"{name!r} would have {len(items):,} videos; a playlist can have at most {MAX_PLAYLIST_ITEMS:,}."
        )
    return items
