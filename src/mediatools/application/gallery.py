from __future__ import annotations

import asyncio
import dataclasses
import datetime
import logging
import re
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import Protocol

from ..contracts import (
    CombinedTranscripts,
    DirectoryPage,
    ImageSummary,
    StreamSource,
    StreamSources,
    SubdirectorySummary,
    SubtitleTrack,
    VideoSummary,
)
from ..index_db import (
    MediaDirIndexDoc,
    MediaDirIndexNotFoundError,
    VideoFileNotFoundError,
    VideoIndexDoc,
    index_hash_func,
)
from ..index_db.mediadir_index_collection import IndexImageFile, IndexVideoFile
from ..util import fname_to_id, fname_to_title, format_memory
from ..video.ffmpeg import NoResolutionError, NoVideoStreamError
from ..video.subtitles import preferred_track
from .errors import (
    DirectoryNotIndexedError,
    MediaFileNotFoundError,
)
from .libraries import Libraries
from .site_settings import LiveSettings

logger = logging.getLogger(__name__)

_THUMB_ID = re.compile(r"[A-Za-z0-9_-]+(?:\.gif)?")
# Containers browsers commonly play natively; others (mkv, avi, ...) would stall a clip stream.
STREAMABLE_SUFFIXES = frozenset({".mp4", ".m4v", ".mov", ".webm"})
_TRANSCRIPT_BATCH = 100


class VideoLocator(Protocol):
    async def videos_in(self, folders: Collection[Path]) -> list[IndexVideoFile]: ...
    async def find_by_path_prefix(self, prefix: Path) -> list[MediaDirIndexDoc]: ...


async def videos_at(
    libraries: Libraries, dirs: VideoLocator, paths: Iterable[str],
) -> list[tuple[str, list[IndexVideoFile]]]:
    '''The indexed videos at each gallery path: the video itself, or every video beneath a folder, sorted by path.'''
    targets = [(rel, libraries.resolve(rel)) for rel in paths]
    by_path = {f.path: f for f in await dirs.videos_in({path.parent for _, path in targets})}
    found: list[tuple[str, list[IndexVideoFile]]] = []
    for rel, path in targets:
        if path in by_path:
            found.append((rel, [by_path[path]]))
            continue
        beneath = [f for doc in await dirs.find_by_path_prefix(path) for f in doc.video_files.values()]
        found.append((rel, sorted(beneath, key=lambda f: libraries.rel(f.path).lower())))
    return found


class DirectoryIndexReader(VideoLocator, Protocol):
    async def find_by_path(self, path: Path) -> MediaDirIndexDoc | None: ...
    async def find_direct_subdirs(self, path: Path) -> list[MediaDirIndexDoc]: ...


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
    dirs: DirectoryIndexReader
    videos: VideoIndexReader
    favorites: FavoriteReader
    favorite_folders: FavoriteReader

    async def directory_page(self, rel_path: str = ".") -> DirectoryPage:
        if self.libraries.is_top(rel_path):
            return await self._top_page()
        path = self.libraries.resolve(rel_path)
        dir_doc = await self._dir_doc(path, rel_path)
        subdirs = await self.dirs.find_direct_subdirs(path)
        return await self._build_page(dir_doc, subdirs)

    async def _dir_doc(self, path: Path, rel_path: str) -> MediaDirIndexDoc:
        try:
            doc = await self.dirs.find_by_path(path)
        except MediaDirIndexNotFoundError:
            doc = None
        if doc is not None:
            return doc
        if self.libraries.is_root(path):  # added, but not scanned yet
            return MediaDirIndexDoc(path_str=str(path), subpaths={}, video_files={}, image_files={}, other_files={})
        raise DirectoryNotIndexedError(f"Page not found: {rel_path}")

    async def _top_page(self) -> DirectoryPage:
        subpages = await self._subpages([await self._dir_doc(r.path, r.name) for r in self.libraries.items])
        return DirectoryPage(
            page_path_rel=".", directory_paths=[str(r.path) for r in self.libraries.items],
            idx=fname_to_id("Libraries"), name="Libraries", files_size_str=format_memory(0),
            vids=[], clips=[], images=[], subpages=subpages,
            num_vids=0, num_imgs=0, num_subpages=len(subpages),
        )

    async def _docs_under(self, rel_path: str) -> list[MediaDirIndexDoc]:
        '''Indexed folders at or beneath a gallery path; every library's at the top level.'''
        roots = self.libraries.roots if self.libraries.is_top(rel_path) else (self.libraries.resolve(rel_path),)
        return [doc for root in roots for doc in await self.dirs.find_by_path_prefix(root)]

    async def list_directories(self) -> list[str]:
        return [self.libraries.rel(doc.path) for doc in await self._docs_under(".")]

    async def list_videos(self) -> list[str]:
        return [self.libraries.rel(ivf.path) for doc in await self._docs_under(".") for ivf in doc.video_files.values()]

    async def stream_sources(self, rel_path: str = ".") -> StreamSources:
        '''Browser-playable videos under a folder (recursively) with their durations, for random-clip streams.'''
        if self.libraries.is_top(rel_path):
            folder = "."
        else:
            path = self.libraries.resolve(rel_path)
            await self._dir_doc(path, rel_path)
            folder = self.libraries.rel(path)
        files = [
            ivf
            for doc in await self._docs_under(rel_path)
            for ivf in doc.video_files.values()
            if ivf.path.suffix.lower() in STREAMABLE_SUFFIXES
        ]
        durations = await self.videos.durations({ivf.file_hash for ivf in files})
        items = sorted(
            (
                StreamSource(path=self.libraries.rel(ivf.path), duration=durations[ivf.file_hash])
                for ivf in files
                if durations.get(ivf.file_hash, 0) > 0
            ),
            key=lambda s: s.path,
        )
        return StreamSources(folder=folder, items=items, total_duration=sum(s.duration for s in items))

    def media_file(self, rel_path: str) -> Path:
        path = self.libraries.resolve(rel_path)
        if not path.is_file():
            raise MediaFileNotFoundError(f"File not found: {rel_path}")
        return path

    async def indexed_subtitle_tracks(self, rel_path: str) -> list[SubtitleTrack] | None:
        """Return the stored embedded and Whisper tracks, or None when the video's subtitles were never indexed."""
        video = self.media_file(rel_path)
        file_hash = await asyncio.to_thread(index_hash_func, video)
        try:
            document = await self.videos.find_by_hash(file_hash)
        except VideoFileNotFoundError:
            return None
        tracks = document.transcript_tracks
        return tracks if tracks or document.subtitles_indexed else None

    async def combined_transcripts(self, paths: Iterable[str]) -> CombinedTranscripts:
        '''The stored transcripts of the given videos, and of all videos beneath the given folders, as one text.'''
        files: dict[str, IndexVideoFile] = {}
        missing: list[str] = []
        for rel, found in await videos_at(self.libraries, self.dirs, paths):
            if not found:
                missing.append(rel)
            for file in found:
                files.setdefault(self.libraries.rel(file.path), file)
        # In batches, since the documents with all their timed cues are far larger than the text.
        items = list(files.items())
        sections: list[str] = []
        for start in range(0, len(items), _TRANSCRIPT_BATCH):
            batch = items[start:start + _TRANSCRIPT_BATCH]
            docs = await self.videos.find_many({file.file_hash for _, file in batch}, with_cues=True)
            for rel, file in batch:
                doc = docs.get(file.file_hash)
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

    async def video_summaries(self, files: Collection[IndexVideoFile]) -> dict[str, VideoSummary]:
        '''Summaries by hash of the given files, from any folders. Files without usable probe data are left out.'''
        hashes = [f.file_hash for f in files]
        favorites = await self.favorites.among(hashes)
        docs = await self.videos.find_many(hashes)

        def build() -> dict[str, VideoSummary]:
            result: dict[str, VideoSummary] = {}
            for ivf in files:
                if (doc := docs.get(ivf.file_hash)) is None:
                    continue
                try:
                    result[ivf.file_hash] = self._video_summary(ivf, doc, ivf.file_hash in favorites)
                except Exception:
                    logger.warning("Skipping video %s", ivf.path_str, exc_info=True)
            return result

        return await asyncio.to_thread(build)

    def has_thumb(self, file_hash: str) -> bool:
        return (self.settings.thumb_path / f"{file_hash}.gif").exists()

    async def _build_page(self, dir_doc: MediaDirIndexDoc, subdirs: list[MediaDirIndexDoc]) -> DirectoryPage:
        favorites = await self.favorites.among([ivf.file_hash for ivf in dir_doc.video_files.values()])
        video_items: list[VideoSummary] = []
        for ivf in sorted(dir_doc.video_files.values(), key=lambda v: v.name.lower()):
            try:
                vid_doc = await self.videos.find_by_hash(ivf.file_hash)
                video_items.append(self._video_summary(ivf, vid_doc, ivf.file_hash in favorites))
            except Exception:
                logger.warning("Skipping video %s", ivf.path_str, exc_info=True)

        images = [
            self._image_summary(iif)
            for iif in sorted(dir_doc.image_files.values(), key=lambda i: i.name.lower())
        ]
        # Stable sort: favorites first, name order within each group.
        video_items.sort(key=lambda v: not v.is_favorite)
        subpages = await self._subpages(subdirs)
        total_size = sum(f.stat.size for f in dir_doc.video_files.values()) + sum(
            f.stat.size for f in dir_doc.image_files.values()
        )

        rel = self.libraries.rel(dir_doc.path)
        return DirectoryPage(
            page_path_rel=rel,
            directory_paths=[str(dir_doc.path)],
            idx=fname_to_id(rel.rsplit("/", 1)[-1]),
            name=self._title(rel),
            files_size_str=format_memory(total_size),
            vids=[v for v in video_items if not v.is_clip],
            clips=[v for v in video_items if v.is_clip],
            images=images,
            subpages=subpages,
            num_vids=len(dir_doc.video_files),
            num_imgs=len(dir_doc.image_files),
            num_subpages=len(subdirs),
        )

    async def _subpages(self, subdirs: list[MediaDirIndexDoc]) -> list[SubdirectorySummary]:
        rels = [self.libraries.rel(sd.path) for sd in subdirs]
        favorites = await self.favorite_folders.among(rels)
        subpages = [
            await self._subdir_summary(sd, rel, rel in favorites)
            for rel, sd in sorted(zip(rels, subdirs), key=lambda item: item[0].lower())
        ]
        subpages.sort(key=lambda s: not s.is_favorite)
        return subpages

    def _title(self, rel: str) -> str:
        '''A library keeps the name it was given; folder names are made readable.'''
        return fname_to_title(rel.rsplit("/", 1)[1]) if "/" in rel else rel

    def _video_summary(self, ivf: IndexVideoFile, vid_doc: VideoIndexDoc, is_favorite: bool) -> VideoSummary:
        vid_path = ivf.path
        tags = vid_doc.probe.tags or {}
        created_ts: datetime.datetime | None = None
        if "creation_time" in tags:
            try:
                created_ts = datetime.datetime.fromisoformat(str(tags["creation_time"]))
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
            vid_path_rel=self.libraries.rel(vid_path),
            file_name=vid_path.name,
            absolute_path=str(vid_path),
            thumb_exists=self.has_thumb(vid_doc.file_hash),
            idx=fname_to_id(vid_path.stem),
            vid_title=fname_to_title(vid_path.stem),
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

    def _image_summary(self, iif: IndexImageFile) -> ImageSummary:
        width, height = iif.res
        return ImageSummary(
            img_path_rel=self.libraries.rel(iif.path),
            title=fname_to_title(iif.path.stem),
            aspect=width / height if height else 1.0,
        )

    async def _subdir_summary(self, sd: MediaDirIndexDoc, rel: str, is_favorite: bool) -> SubdirectorySummary:
        all_docs = await self.dirs.find_by_path_prefix(sd.path)
        thumbs = [
            ivf.file_hash
            for doc in all_docs
            for ivf in doc.video_files.values()
            if self.has_thumb(ivf.file_hash)
        ]
        return SubdirectorySummary(
            page_path_rel=rel,
            idx=fname_to_id(rel.rsplit("/", 1)[-1]),
            name=self._title(rel),
            num_vids=sum(len(doc.video_files) for doc in all_docs),
            num_imgs=sum(len(doc.image_files) for doc in all_docs),
            num_other=sum(len(doc.other_files) for doc in all_docs),
            num_subpages=len(sd.subpaths),
            subfolder_thumbs_all=thumbs,
            is_favorite=is_favorite,
        )
