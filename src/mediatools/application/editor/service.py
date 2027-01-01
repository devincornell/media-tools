from __future__ import annotations

import asyncio
import dataclasses
import datetime
import os
import typing
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path

from ...contracts import VideoSummary
from ...contracts.editor import (
    MAX_CLIPS,
    AudioFile,
    AudioList,
    EditorFolder,
    EditorMedia,
    EffectCatalog,
    ProjectAdded,
    ProjectAddRequest,
    ProjectClip,
    ProjectCreateRequest,
    ProjectDoc,
    ProjectFrame,
    ProjectList,
    ProjectMusic,
    ProjectRenameRequest,
    ProjectRenderRequest,
    ProjectSaved,
    ProjectSaveRequest,
    ProjectSummary,
    ProjectView,
    StillRequest,
    Waveform,
)
from ...contracts.studio import GraphList
from ...index_db import (
    GalleryEntry,
    MediaJobCollection,
    MediaJobRecord,
    ProjectRecord,
)
from ...jobs import Job, JobManager, new_job_id
from ...video.ffmpeg import FFMPEGError, probe_join_clip
from ...video.ffmpeg.filtergraph import FilterCatalog, GraphRef
from ..errors import (
    InvalidJobRequestError,
    InvalidProjectError,
    MediaFileNotFoundError,
    PathOutsideRootError,
    ProjectConflictError,
    ProjectNotFoundError,
)
from ..gallery_tree import GalleryTree
from ..libraries import Libraries
from ..media_jobs import PROJECT_RENDER
from .clip_graph import clip_graph, graph_effect, still_graph
from .effects import EFFECTS, Size
from .media import MediaReader
from .render import RenderPlan, SavedGraph

COVER_THUMBS = 4
MAX_LISTED = 400
FRAME_RATES = (24, 25, 30, 50, 60)
AUDIO_SUFFIXES = frozenset({".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma", ".aif", ".aiff"})
_ATTEMPTS = 10


class ProjectStore(typing.Protocol):
    async def list_all(self) -> list[ProjectRecord]: ...
    async def get(self, project_id: str) -> ProjectRecord | None: ...
    async def insert(self, record: ProjectRecord) -> None: ...
    async def replace(self, record: ProjectRecord, expected_revision: int) -> bool: ...
    async def delete(self, project_id: str) -> bool: ...


class DurationReader(typing.Protocol):
    async def durations(self, file_hashes: Collection[str]) -> dict[str, float]: ...


class VideoSummarizer(typing.Protocol):
    async def video_summaries(self, files: Sequence[GalleryEntry]) -> dict[str, VideoSummary]: ...
    def has_thumb(self, file_hash: str) -> bool: ...


class GraphLibrary(typing.Protocol):
    async def list_graphs(self) -> GraphList: ...
    async def graph_refs(self, graph_ids: Collection[str]) -> dict[str, GraphRef]: ...


@dataclasses.dataclass(frozen=True)
class EditorService:
    '''Video projects: clips of gallery videos in a row, with effects and music, that are rendered into one video.

    Clips identify their video by index hash and music its file by gallery entry, so both follow files that are moved or
    renamed. Media that can't be found stays in the project: it may come back.
    '''

    store: ProjectStore
    tree: GalleryTree
    videos: DurationReader
    gallery: VideoSummarizer
    graphs: GraphLibrary
    catalog: FilterCatalog
    libraries: Libraries
    jobs: JobManager
    records: MediaJobCollection
    media: MediaReader = dataclasses.field(default_factory=MediaReader)

    # ------------------------------------------------------------ Projects

    async def list_all(self) -> ProjectList:
        return ProjectList(items=[await self._summary(r) for r in await self.store.list_all()])

    async def get(self, project_id: str) -> ProjectView:
        record = await self._record(project_id)
        doc = ProjectDoc.model_validate(record.doc)
        files = await self.tree.locate_videos((c.hash, c.path) for c in doc.clips)
        tracks = await self._locate_music(doc.music)
        doc = _follow(doc, files, tracks)
        summaries = await self.gallery.video_summaries(list({e.hash: e for e in files.values()}.values()))
        return ProjectView(
            id=record.id, name=record.name, revision=record.revision, updated_at=record.updated_at, doc=doc,
            videos=summaries, audio={k: _audio_file(e) for k, e in tracks.items()},
        )

    async def create(self, request: ProjectCreateRequest) -> ProjectSummary:
        clips = await self._whole_videos(request.paths)
        return await self._insert(request.name, ProjectDoc(clips=clips, frame=await self._frame_like(clips)))

    async def duplicate(self, project_id: str) -> ProjectSummary:
        source = await self._record(project_id)
        return await self._insert(f"{source.name[:113]} (copy)", ProjectDoc.model_validate(source.doc))

    async def rename(self, project_id: str, request: ProjectRenameRequest) -> ProjectSummary:
        return await self._summary(await self._edit(project_id, lambda _: {"name": request.name}))

    async def add(self, project_id: str, request: ProjectAddRequest) -> ProjectAdded:
        '''Append whole videos as clips.'''
        await self._record(project_id)
        new = await self._whole_videos(request.paths)
        frame = await self._frame_like(new)

        def change(record: ProjectRecord) -> dict[str, typing.Any]:
            doc = ProjectDoc.model_validate(record.doc)
            if len(doc.clips) + len(new) > MAX_CLIPS:
                raise InvalidProjectError(f"A project can have at most {MAX_CLIPS:,} clips.")
            changes: dict[str, typing.Any] = {"clips": [*doc.clips, *new]}
            if not doc.clips and doc.frame == ProjectFrame():
                changes["frame"] = frame
            return {"doc": _dump(doc.model_copy(update=changes))}

        return ProjectAdded(project=await self._summary(await self._edit(project_id, change)), added=len(new))

    async def save(self, project_id: str, request: ProjectSaveRequest) -> ProjectSaved:
        record = await self._record(project_id)
        updated = _changed(record, {"name": request.name, "doc": _dump(request.doc)})
        if record.revision != request.revision or not await self.store.replace(updated, request.revision):
            raise ProjectConflictError("This project was changed in another window.")
        return ProjectSaved(revision=updated.revision, updated_at=updated.updated_at)

    async def delete(self, project_id: str) -> None:
        if not await self.store.delete(project_id):
            raise ProjectNotFoundError(f"Project not found: {project_id}")

    # ------------------------------------------------------------ Media

    async def browse(self, path: str, query: str = "") -> EditorMedia:
        '''The folders and videos in a gallery folder. With `query`, the videos anywhere beneath it that match.'''
        words = query.casefold().split()
        at_top = self.libraries.is_top(path)
        if at_top and not words:
            folders = [EditorFolder(name=r.name, path=r.name) for r in self.libraries.items]
            return EditorMedia(path=".", folders=sorted(folders, key=lambda f: f.name.lower()), videos=[], truncated=False)
        here = "." if at_top else self.libraries.gallery_path(path)
        if not at_top and await self.tree.folder(here) is None:
            raise MediaFileNotFoundError(f"Folder not found: {path}")
        entries = await self.tree.beneath(here, ["video"]) if words else await self.tree.children(here)
        found = sorted(
            (e for e in entries if e.kind == "video" and all(w in e.path.casefold() for w in words)), key=lambda e: e.path.lower(),
        )
        shown = found[:MAX_LISTED]
        summaries = await self.gallery.video_summaries(shown)
        folders = [EditorFolder(name=e.name, path=e.path) for e in entries if e.is_folder]
        return EditorMedia(
            path=here, folders=sorted(folders, key=lambda f: f.name.lower()),
            videos=[summaries[e.hash] for e in shown if e.hash in summaries], truncated=len(found) > len(shown),
        )

    async def audio_files(self) -> AudioList:
        '''Every audio file in the gallery.'''
        entries = [e for e in await self.tree.beneath(".", ["other"]) if Path(e.name).suffix.lower() in AUDIO_SUFFIXES]
        return AudioList(items=[_audio_file(e) for e in sorted(entries, key=lambda e: e.path.lower())])

    async def picture(self, file_hash: str, at: float, height: int) -> bytes:
        return await self.media.picture(await self._video_file(file_hash), at, height)

    async def video_waveform(self, file_hash: str) -> Waveform:
        durations = await self.videos.durations([file_hash])
        return await self.media.waveform(await self._video_file(file_hash), durations.get(file_hash, 0.0))

    async def audio_waveform(self, entry_id: str) -> Waveform:
        entry = await self.tree.file_by_id(entry_id)
        if entry is None or entry.file is None:
            raise MediaFileNotFoundError("This audio file isn't in the gallery any more.")
        return await self.media.waveform(Path(entry.file))

    async def _video_file(self, file_hash: str) -> Path:
        entry = next((e for e in await self.tree.videos_by_hash([file_hash]) if e.file and os.path.isfile(e.file)), None)
        if entry is None or entry.file is None:
            raise MediaFileNotFoundError(f"Video not found: {file_hash}")
        return Path(entry.file)

    # ------------------------------------------------------------ Effects

    async def effects(self) -> EffectCatalog:
        graphs = [graph_effect(g) for g in (await self.graphs.list_graphs()).items]
        return EffectCatalog(effects=[e.info for e in EFFECTS.values()], graphs=[g for g in graphs if g is not None])

    async def still(self, request: StillRequest) -> bytes:
        '''A JPEG of one moment of a clip with all of its effects.'''
        clip = request.clip
        path = await self._video_file(clip.hash)
        refs = await self._graph_refs([clip])
        try:
            info = await asyncio.to_thread(probe_join_clip, path)
        except FFMPEGError as e:
            raise InvalidProjectError(f"{path.name} can't be read.") from e
        graph = await asyncio.to_thread(
            still_graph, clip, request.frame, request.height, Size(info.width, info.height), self.catalog, refs,
        )
        at = min(request.at, max(0.0, info.duration - 0.05))
        image = await self.media.jpeg([
            "-ss", f"{at:.4f}", "-i", str(path), "-filter_complex", graph.filter_complex, "-map", graph.outputs[0].maps[0],
        ])
        if not image:
            raise InvalidProjectError("ffmpeg can't make a picture with these effects.")
        return image

    async def _graph_refs(self, clips: Iterable[ProjectClip]) -> dict[str, GraphRef]:
        ids = {e.graph_id for c in clips for e in c.effects if e.enabled and e.kind == "graph" and e.graph_id}
        return await self.graphs.graph_refs(ids) if ids else {}

    # ------------------------------------------------------------ Rendering

    async def render(self, project_id: str, request: ProjectRenderRequest) -> Job:
        record = await self._record(project_id)
        if request.revision is not None and request.revision != record.revision:
            raise ProjectConflictError("This project was changed in another window.")
        doc = ProjectDoc.model_validate(record.doc)
        if not doc.clips:
            raise InvalidJobRequestError("Add a clip first.")
        files = await self.tree.locate_videos((c.hash, c.path) for c in doc.clips)
        tracks = await self._locate_music(doc.music)
        clip_files = [_file(files.get(c.hash), f"Clip {i}", c.path) for i, c in enumerate(doc.clips, 1)]
        music_files = [_file(tracks.get(m.entry_id), "Music", m.path) for m in doc.music]
        output = await asyncio.to_thread(self._output, request, [*clip_files, *music_files])
        refs = await self._graph_refs(doc.clips)
        try:
            await asyncio.to_thread(self._check_effects, doc, refs)
        except InvalidProjectError as e:
            raise InvalidJobRequestError(str(e)) from e

        plan = RenderPlan(
            doc=doc, clip_files=clip_files, music_files=music_files,
            graphs={k: SavedGraph(name=r.name, doc=r.doc) for k, r in refs.items()},
        )
        job_id = new_job_id()
        # Record first: the job only becomes claimable once its parameters exist.
        await self.records.insert(MediaJobRecord(
            job_id=job_id, job_type=PROJECT_RENDER, target_path=self.libraries.rel(output.parent),
            params={
                "project_id": record.id, "project_name": record.name, "clips": len(doc.clips),
                "output": self.libraries.rel(output), "overwrite": request.overwrite, "quality": request.quality,
                "use_cuda": request.use_cuda, "plan": plan.model_dump(mode="json"),
            },
        ))
        return await self.jobs.submit(PROJECT_RENDER, job_id=job_id, max_attempts=2)

    def _check_effects(self, doc: ProjectDoc, refs: Mapping[str, GraphRef]) -> None:
        for i, clip in enumerate(doc.clips, 1):
            if clip.effects:
                try:
                    clip_graph(clip, doc.frame, 1, Size(1920, 1080), self.catalog, refs, sound="silence")
                except InvalidProjectError as e:
                    raise InvalidProjectError(f"Clip {i}: {e}") from e

    def _output(self, request: ProjectRenderRequest, sources: Collection[str]) -> Path:
        try:
            output = self.libraries.resolve_available(request.output)
        except PathOutsideRootError as e:
            raise InvalidJobRequestError(str(e)) from e
        if output.suffix.lower() != ".mp4" or output.name.startswith("."):
            raise InvalidJobRequestError("The output needs a name that ends in .mp4.")
        if os.path.realpath(output) in {os.path.realpath(s) for s in sources}:
            raise InvalidJobRequestError("The output can't replace a file that the project uses.")
        if output.is_dir():
            raise InvalidJobRequestError(f"Output is a folder: {request.output}")
        if output.exists() and not request.overwrite:
            raise InvalidJobRequestError(f"Output already exists: {request.output}")
        existing = next(p for p in output.parents if os.path.lexists(p))
        if not existing.is_dir():
            raise InvalidJobRequestError(f"Can't create {request.output}: {self.libraries.rel(existing)} is a file, not a folder.")
        if not os.access(existing, os.W_OK | os.X_OK):
            raise InvalidJobRequestError(f"The server can't write to {self.libraries.rel(existing)}.")
        return output

    # ------------------------------------------------------------ Storage

    async def _record(self, project_id: str) -> ProjectRecord:
        record = await self.store.get(project_id)
        if record is None:
            raise ProjectNotFoundError(f"Project not found: {project_id}")
        return record

    async def _insert(self, name: str, doc: ProjectDoc) -> ProjectSummary:
        now = datetime.datetime.now(datetime.UTC)
        record = ProjectRecord(id=uuid.uuid4().hex, name=name, doc=_dump(doc), created_at=now, updated_at=now)
        await self.store.insert(record)
        return await self._summary(record)

    async def _edit(self, project_id: str, change: Callable[[ProjectRecord], dict[str, typing.Any]]) -> ProjectRecord:
        '''Apply `change` to the latest version, again if someone else changed the project at the same time.'''
        for _ in range(_ATTEMPTS):
            record = await self._record(project_id)
            updated = _changed(record, change(record))
            if await self.store.replace(updated, record.revision):
                return updated
        raise ProjectConflictError("The project is being changed by someone else. Try again.")

    async def _whole_videos(self, paths: Iterable[str]) -> list[ProjectClip]:
        '''A clip for each video at the given gallery paths, with each folder replaced by the videos beneath it.'''
        found = await self.tree.videos_at(paths)
        durations = await self.videos.durations({e.hash for _, files in found for e in files if e.hash})
        clips: list[ProjectClip] = []
        for path, files in found:
            usable = [e for e in files if e.hash and durations.get(e.hash, 0) >= 0.1]
            if not usable:
                raise MediaFileNotFoundError(f"There are no indexed videos at {path}. It may have been moved or removed.")
            clips += [ProjectClip(id=uuid.uuid4().hex[:12], hash=e.hash or "", path=e.path, start=0, end=durations[e.hash or ""]) for e in usable]
        if len(clips) > MAX_CLIPS:
            raise InvalidProjectError(f"A project can have at most {MAX_CLIPS:,} clips.")
        return clips

    async def _frame_like(self, clips: Sequence[ProjectClip]) -> ProjectFrame:
        '''The format of the first clip's video, which a new project takes (as `adoptFormat` does in the browser).'''
        if not clips:
            return ProjectFrame()
        try:
            video = await asyncio.to_thread(probe_join_clip, await self._video_file(clips[0].hash))
        except (FFMPEGError, MediaFileNotFoundError):
            return ProjectFrame()
        width, height = (min(7680, max(32, round(v / 2) * 2)) for v in (video.width, video.height))
        return ProjectFrame(width=width, height=height, fps=next((r for r in FRAME_RATES if video.fps <= r + 0.05), 60))

    async def _locate_music(self, music: Iterable[ProjectMusic]) -> dict[str, GalleryEntry]:
        found: dict[str, GalleryEntry] = {}
        for track in music:
            if track.entry_id not in found and (entry := await self.tree.file_by_id(track.entry_id, track.path)) is not None:
                found[track.entry_id] = entry
        return found

    async def _summary(self, record: ProjectRecord) -> ProjectSummary:
        doc = ProjectDoc.model_validate(record.doc)
        hashes = list(dict.fromkeys(c.hash for c in doc.clips))

        def cover() -> list[str]:
            return [h for _, h in zip(range(COVER_THUMBS), (h for h in hashes if self.gallery.has_thumb(h)))]

        return ProjectSummary(
            id=record.id, name=record.name, num_clips=len(doc.clips), duration=sum(c.duration for c in doc.clips),
            cover_hashes=await asyncio.to_thread(cover), created_at=record.created_at, updated_at=record.updated_at,
        )


def _dump(doc: ProjectDoc) -> dict[str, typing.Any]:
    return doc.model_dump(mode="json")


def _changed(record: ProjectRecord, changes: Mapping[str, typing.Any]) -> ProjectRecord:
    return record.model_copy(update={
        **changes, "revision": record.revision + 1, "updated_at": datetime.datetime.now(datetime.UTC),
    })


def _follow(doc: ProjectDoc, files: Mapping[str, GalleryEntry], tracks: Mapping[str, GalleryEntry]) -> ProjectDoc:
    '''The document with the current hashes and paths of media that was moved or changed. Stored with the next save.'''
    return doc.model_copy(update={
        "clips": [
            c.model_copy(update={"hash": e.hash or "", "path": e.path}) if (e := files.get(c.hash)) else c for c in doc.clips
        ],
        "music": [m.model_copy(update={"path": e.path}) if (e := tracks.get(m.entry_id)) else m for m in doc.music],
    })


def _file(entry: GalleryEntry | None, what: str, path: str) -> str:
    if entry is None or entry.file is None or not os.path.isfile(entry.file):
        raise InvalidJobRequestError(f"{what} can't be found: {path}. Remove it from the project, or bring the file back.")
    return entry.file


def _audio_file(entry: GalleryEntry) -> AudioFile:
    return AudioFile(entry_id=entry.id, name=entry.name, path=entry.path, size=entry.size)
