from __future__ import annotations

import asyncio
import collections
import dataclasses
import datetime
import logging
import os
import re
from collections.abc import Collection, Iterable, Sequence
from pathlib import Path
from typing import Protocol

from ..contracts import (
    CombinedTranscripts,
    DirectoryPage,
    GalleryFolderListing,
    GallerySubfolder,
    ImageSummary,
    StreamSource,
    StreamSources,
    SubdirectorySummary,
    SubtitleTrack,
    VideoSummary,
)
from ..index_db import (
    GalleryEntry,
    VideoFileNotFoundError,
    VideoIndexDoc,
    index_hash_func,
)
from ..util import fname_to_id, fname_to_title, format_memory
from ..video.ffmpeg import NoResolutionError, NoVideoStreamError
from ..video.subtitles import preferred_track
from .errors import (
    DirectoryNotIndexedError,
    MediaFileNotFoundError,
)
from .gallery_tree import GalleryTree
from .libraries import Libraries
from .site_settings import LiveSettings

logger = logging.getLogger(__name__)

_THUMB_ID = re.compile(r"[A-Za-z0-9_-]+(?:\.gif)?")
# Containers browsers commonly play natively; others (mkv, avi, ...) would stall a clip stream.
STREAMABLE_SUFFIXES = frozenset({".mp4", ".m4v", ".mov", ".webm"})
_TRANSCRIPT_BATCH = 100


def _file_of(entry: GalleryEntry) -> Path:
    assert entry.file is not None
    return Path(entry.file)


def _hash_of(entry: GalleryEntry) -> str:
    return entry.hash or ""


class VideoIndexReader(Protocol):
    async def find_by_hash(self, file_hash: str) -> VideoIndexDoc: ...
    async def durations(self, file_hashes: Collection[str]) -> dict[str, float]: ...
    async def find_many(self, file_hashes: Collection[str], with_cues: bool = False) -> dict[str, VideoIndexDoc]: ...


class FavoriteReader(Protocol):
    async def among(self, file_hashes: Collection[str]) -> set[str]: ...


@dataclasses.dataclass(frozen=True)
class GalleryService:
    '''Read-only browsing use cases over the indexed libraries.'''

    libraries: Libraries
    settings: LiveSettings
    tree: GalleryTree
    videos: VideoIndexReader
    favorites: FavoriteReader
    favorite_folders: FavoriteReader

    async def directory_page(self, rel_path: str = ".", flatten: bool = False) -> DirectoryPage:
        if self.libraries.is_top(rel_path):
            return await self._top_page(flatten)
        folder = await self._folder(rel_path)
        beneath = await self.tree.beneath(folder.path)
        return await self._build_page(folder, beneath, flatten)

    async def _folder(self, rel_path: str) -> GalleryEntry:
        folder = await self.tree.folder(rel_path)
        if folder is None:
            raise DirectoryNotIndexedError(f"Page not found: {rel_path}")
        return folder

    async def _top_page(self, flattened: bool = False) -> DirectoryPage:
        if flattened:
            beneath = [entry for library in self.libraries.items for entry in await self.tree.beneath(library.name)]
            root = GalleryEntry(
                kind="folder",
                path=".",
                dirs=[str(self.libraries.items[0].path)] if self.libraries.items else [],
            )
            page = await self._build_page(root, beneath, True)
            return page.model_copy(update={
                "page_path_rel": ".",
                "directory_paths": [str(r.path) for r in self.libraries.items],
                "disk_folder": ".",
                "idx": fname_to_id("Libraries"),
                "name": "Libraries",
            })
        subpages = await self._subpages({r.name: await self.tree.beneath(r.name) for r in self.libraries.items})
        return DirectoryPage(
            page_path_rel=".", directory_paths=[str(r.path) for r in self.libraries.items], disk_folder=".",
            idx=fname_to_id("Libraries"), name="Libraries", files_size_str=format_memory(0),
            vids=[], clips=[], images=[], subpages=subpages,
            num_vids=0, num_imgs=0, num_subpages=len(subpages),
        )

    async def subfolders(self, rel_path: str) -> GalleryFolderListing:
        folder = await self._folder(rel_path)
        beneath = await self.tree.beneath(folder.path)
        start = len(folder.path) + 1
        files = collections.Counter(e.path[start:].partition("/")[0] for e in beneath if not e.is_folder and e.parent != folder.path)
        parents = {e.parent for e in beneath if e.is_folder}
        return GalleryFolderListing(
            path=folder.path,
            parent=folder.parent or None,
            files=sum(not e.is_folder and e.parent == folder.path for e in beneath),
            folders=[
                GallerySubfolder(name=e.name, path=e.path, files=files[e.name], has_subfolders=e.path in parents)
                for e in sorted(beneath, key=lambda e: e.name.lower()) if e.is_folder and e.parent == folder.path
            ],
        )

    async def list_directories(self) -> list[str]:
        return [r.name for r in self.libraries.items] + [e.path for e in await self.tree.beneath(".", ["folder"])]

    async def list_videos(self) -> list[str]:
        return [e.path for e in await self.tree.beneath(".", ["video"])]

    async def stream_sources(self, rel_path: str = ".") -> StreamSources:
        '''Browser-playable videos under a folder (recursively) with their durations, for random-clip streams.'''
        folder = "." if self.libraries.is_top(rel_path) else (await self._folder(rel_path)).path
        files = [
            e for e in await self.tree.beneath(folder, ["video"])
            if _file_of(e).suffix.lower() in STREAMABLE_SUFFIXES
        ]
        durations = await self.videos.durations({_hash_of(e) for e in files})
        items = sorted(
            (
                StreamSource(path=e.path, duration=durations[_hash_of(e)])
                for e in files
                if durations.get(_hash_of(e), 0) > 0
            ),
            key=lambda s: s.path,
        )
        return StreamSources(folder=folder, items=items, total_duration=sum(s.duration for s in items))

    async def media_file(self, rel_path: str) -> Path:
        '''The file on disk behind a gallery path.'''
        entry = await self.tree.file(rel_path)
        if entry is None or not _file_of(entry).is_file():
            raise MediaFileNotFoundError(f"File not found: {rel_path}")
        return _file_of(entry)

    def file_on_disk(self, disk_path: str) -> Path:
        '''A file by its place in a library's folder, whether or not the gallery shows it.'''
        path = self.libraries.resolve(disk_path)
        if not path.is_file():
            raise MediaFileNotFoundError(f"File not found: {disk_path}")
        return path

    async def gallery_folder_for(self, disk_path: str) -> str:
        '''The gallery folder that shows a file on disk, or the new files of a folder on disk.'''
        if self.libraries.is_top(disk_path):
            return "."
        path = self.libraries.resolve(disk_path)
        if (shown := await self.tree.path_of_file(path)) is not None:
            return shown.rpartition("/")[0]
        folder = await self.tree.folder_path_of_dir(path) or await self.tree.folder_path_of_dir(path.parent)
        if folder is None:
            raise MediaFileNotFoundError(f"{disk_path} is not shown in the gallery.")
        return folder

    async def indexed_subtitle_tracks(self, rel_path: str) -> list[SubtitleTrack] | None:
        """Return the stored embedded and Whisper tracks, or None when the video's subtitles were never indexed."""
        video = await self.media_file(rel_path)
        file_hash = await asyncio.to_thread(index_hash_func, video)
        try:
            document = await self.videos.find_by_hash(file_hash)
        except VideoFileNotFoundError:
            return None
        tracks = document.transcript_tracks
        return tracks if tracks or document.subtitles_indexed else None

    async def combined_transcripts(self, paths: Iterable[str]) -> CombinedTranscripts:
        '''The stored transcripts of the given videos, and of all videos beneath the given folders, as one text.'''
        files: dict[str, GalleryEntry] = {}
        missing: list[str] = []
        for rel, found in await self.tree.videos_at(paths):
            if not found:
                missing.append(rel)
            for file in found:
                files.setdefault(file.path, file)
        # In batches, since the documents with all their timed cues are far larger than the text.
        items = list(files.items())
        sections: list[str] = []
        for start in range(0, len(items), _TRANSCRIPT_BATCH):
            batch = items[start:start + _TRANSCRIPT_BATCH]
            docs = await self.videos.find_many({_hash_of(file) for _, file in batch}, with_cues=True)
            for rel, file in batch:
                doc = docs.get(_hash_of(file))
                track = preferred_track([t for t in doc.transcript_tracks if t.cues]) if doc is not None else None
                if track is None:
                    missing.append(rel)
                    continue
                lines = (" ".join(cue.text.split()) for cue in track.cues)
                sections.append(f"=== {rel} ===\n\n" + "\n".join(lines) + "\n")
        return CombinedTranscripts(
            text="\n\n".join(sections), num_videos=len(sections), without_transcript=missing,
        )

    def thumbnail_file(self, file_hash: str) -> Path:
        if not _THUMB_ID.fullmatch(file_hash):
            raise MediaFileNotFoundError(f"Thumbnail not found: {file_hash}")
        path = self.settings.thumb_path / f"{file_hash.removesuffix('.gif')}.gif"
        if not path.is_file():
            raise MediaFileNotFoundError(f"Thumbnail not found: {file_hash}")
        return path

    async def video_summaries(self, files: Sequence[GalleryEntry]) -> dict[str, VideoSummary]:
        '''Summaries by hash of the given files, from any folders. Files without usable probe data are left out.'''
        hashes = [_hash_of(f) for f in files]
        favorites = await self.favorites.among(hashes)
        docs = await self.videos.find_many(hashes)

        def build() -> dict[str, VideoSummary]:
            result: dict[str, VideoSummary] = {}
            for entry in files:
                file_hash = _hash_of(entry)
                if (doc := docs.get(file_hash)) is None:
                    continue
                try:
                    result[file_hash] = self._video_summary(entry, doc, file_hash in favorites)
                except Exception:
                    logger.warning("Skipping video %s", entry.file, exc_info=True)
            return result

        return await asyncio.to_thread(build)

    def has_thumb(self, file_hash: str) -> bool:
        return (self.settings.thumb_path / f"{file_hash}.gif").exists()

    async def _build_page(
        self, folder: GalleryEntry, beneath: list[GalleryEntry], flattened: bool = False,
    ) -> DirectoryPage:
        files = (
            [e for e in beneath if not e.is_folder]
            if flattened
            else [e for e in beneath if e.parent == folder.path]
        )
        direct = sorted(files, key=lambda e: (e.name.lower(), e.path.lower()))
        videos = [e for e in direct if e.kind == "video"]
        images = [e for e in direct if e.kind == "image"]
        summaries = await self.video_summaries(videos)
        favorites = {h for h, v in summaries.items() if v.is_favorite}
        # Copies of one video share its probe data, but not its place.
        video_items = [
            summaries[h] if summaries[h].vid_path_rel == e.path else self._relocated(summaries[h], e, h in favorites)
            for e in videos if (h := _hash_of(e)) in summaries
        ]
        # Stable sort: favorites first, name order within each group.
        video_items.sort(key=lambda v: not v.is_favorite)

        folders: dict[str, list[GalleryEntry]] = {}
        subpages: list[SubdirectorySummary] = []
        if not flattened:
            folders = {e.path: [] for e in beneath if e.is_folder and e.parent == folder.path}
            start = len(folder.path) + 1
            for entry in beneath:
                top = f"{folder.path}/{entry.path[start:].partition('/')[0]}"
                if entry.path != top and top in folders:
                    folders[top].append(entry)
            subpages = await self._subpages(folders)
        return DirectoryPage(
            page_path_rel=folder.path,
            flattened=flattened,
            directory_paths=folder.dirs,
            disk_folder=self.libraries.rel(Path(folder.dirs[0])) if folder.dirs else ".",
            idx=fname_to_id(folder.name),
            name=self._title(folder.path),
            files_size_str=format_memory(sum(e.size for e in (*videos, *images))),
            vids=[v for v in video_items if not v.is_clip],
            clips=[v for v in video_items if v.is_clip],
            images=[self._image_summary(e) for e in images],
            subpages=subpages,
            num_vids=len(videos),
            num_imgs=len(images),
            num_subpages=len(folders),
        )

    async def _subpages(self, folders: dict[str, list[GalleryEntry]]) -> list[SubdirectorySummary]:
        '''Summaries of folders, given with everything beneath them.'''
        favorites = await self.favorite_folders.among(list(folders))
        durations = await self.videos.durations({
            _hash_of(entry)
            for beneath in folders.values()
            for entry in beneath
            if entry.kind == "video" and entry.hash
        })
        thumbs = await asyncio.to_thread(self._existing_thumbs)
        subpages = [
            self._subdir_summary(path, folders[path], path in favorites, thumbs, durations)
            for path in sorted(folders, key=str.lower)
        ]
        subpages.sort(key=lambda s: not s.is_favorite)
        return subpages

    def _existing_thumbs(self) -> set[str]:
        # One listing instead of a lookup for each of possibly many thousand videos.
        try:
            return {n.removesuffix(".gif") for n in os.listdir(self.settings.thumb_path) if n.endswith(".gif")}
        except OSError:
            return set()

    def _relocated(self, summary: VideoSummary, entry: GalleryEntry, is_favorite: bool) -> VideoSummary:
        path = _file_of(entry)
        stem = Path(entry.name).stem
        return summary.model_copy(update={
            "vid_path_rel": entry.path, "file_name": entry.name, "absolute_path": str(path),
            "disk_path": self.libraries.rel(path), "idx": fname_to_id(stem), "vid_title": fname_to_title(stem),
            "is_favorite": is_favorite,
        })

    def _title(self, rel: str) -> str:
        '''A library keeps the name it was given; folder names are made readable.'''
        return fname_to_title(rel.rsplit("/", 1)[1]) if "/" in rel else rel

    def _video_summary(self, entry: GalleryEntry, vid_doc: VideoIndexDoc, is_favorite: bool) -> VideoSummary:
        path = _file_of(entry)
        stem = Path(entry.name).stem
        tags = vid_doc.probe.tags or {}
        created_ts: datetime.datetime | None = None
        if "creation_time" in tags:
            try:
                created_ts = datetime.datetime.fromisoformat(str(tags["creation_time"]))
                if created_ts.tzinfo is None:
                    created_ts = created_ts.replace(tzinfo=datetime.UTC)
            except (ValueError, TypeError):
                pass

        try:
            video = vid_doc.probe.video
            aspect = video.aspect_ratio
            res_str = vid_doc.probe.resolution_str()
        except (NoVideoStreamError, NoResolutionError):
            video = None
            aspect = 1.0
            res_str = ""
        frame_rate = ""
        if video is not None and video.avg_frame_rate:
            try:
                numerator, denominator = video.avg_frame_rate.split("/", 1)
                fps = float(numerator) / float(denominator)
                frame_rate = f"{fps:.3f}".rstrip("0").rstrip(".")
            except (ValueError, ZeroDivisionError):
                frame_rate = video.avg_frame_rate
        bitrate = ""
        if vid_doc.probe.bit_rate is not None:
            bps = vid_doc.probe.bit_rate
            bitrate = (
                f"{bps / 1_000_000:.2f} Mbps"
                if bps >= 1_000_000
                else f"{bps / 1_000:.0f} Kbps"
            )
        audio = vid_doc.probe.audio_streams[0] if vid_doc.probe.audio_streams else None

        return VideoSummary(
            vid_path_rel=entry.path,
            file_name=entry.name,
            absolute_path=str(path),
            disk_path=self.libraries.rel(path),
            thumb_exists=self.has_thumb(vid_doc.file_hash),
            idx=fname_to_id(stem),
            vid_title=fname_to_title(stem),
            vid_size=vid_doc.stat.size,
            vid_size_str=format_memory(vid_doc.stat.size),
            duration=vid_doc.probe.duration,
            duration_str=vid_doc.probe.duration_str(),
            res_str=res_str,
            format_name=vid_doc.probe.format_name,
            format_long_name=vid_doc.probe.format_long_name,
            video_codec=video.codec_name or "" if video is not None else "",
            audio_codec=audio.codec_name or "" if audio is not None else "",
            pixel_format=video.pix_fmt or "" if video is not None else "",
            frame_rate_str=frame_rate,
            bit_rate_str=bitrate,
            stream_count=vid_doc.probe.nb_streams,
            modified_ts=vid_doc.stat.st_mtime,
            modified=vid_doc.stat.modified_at_str(),
            aspect=aspect,
            hash=vid_doc.file_hash,
            is_clip=vid_doc.probe.duration < self.settings.max_clip_duration,
            created_ts=created_ts.timestamp() if created_ts is not None else None,
            created=created_ts.strftime("%Y-%m-%d %H:%M:%S") if created_ts is not None else None,
            is_favorite=is_favorite,
            has_subtitles=(
                bool(vid_doc.transcript_tracks)
                or not vid_doc.subtitles_indexed
                and any(
                    stream.get("codec_type") == "subtitle"
                    for stream in vid_doc.probe.other_streams
                )
            ),
        )

    @staticmethod
    def _image_summary(entry: GalleryEntry) -> ImageSummary:
        width, height = entry.res or (0, 0)
        return ImageSummary(
            img_path_rel=entry.path,
            title=fname_to_title(Path(entry.name).stem),
            aspect=width / height if height else 1.0,
        )

    def _subdir_summary(
        self,
        path: str,
        beneath: list[GalleryEntry],
        is_favorite: bool,
        thumbs: set[str],
        durations: dict[str, float],
    ) -> SubdirectorySummary:
        kinds = collections.Counter(e.kind for e in beneath)
        return SubdirectorySummary(
            page_path_rel=path,
            idx=fname_to_id(path.rsplit("/", 1)[-1]),
            name=self._title(path),
            num_vids=kinds["video"],
            num_imgs=kinds["image"],
            num_other=kinds["other"],
            num_subpages=sum(e.is_folder and e.parent == path for e in beneath),
            total_size=sum(e.size for e in beneath if not e.is_folder),
            total_duration=sum(
                durations.get(_hash_of(e), 0.0)
                for e in beneath
                if e.kind == "video"
            ),
            subfolder_thumbs_all=[_hash_of(e) for e in beneath if e.kind == "video" and e.hash in thumbs],
            is_favorite=is_favorite,
        )
