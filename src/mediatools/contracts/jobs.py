from __future__ import annotations

import datetime
import os
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from ..constants import VIDEO_FILE_EXTENSIONS


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --------------------------------------------------------------------------- generic jobs

class JobView(_Contract):
    '''Public representation of a job's lifecycle state (no lease or worker internals).'''

    id: Annotated[str, Field(description="Job ID; also the key for application records about this job.")]
    job_type: Annotated[str, Field(description="Versioned job type, e.g. `media.reindex.v1`.")]
    status: Annotated[str, Field(description="One of queued, running, succeeded, failed, canceled.")]
    progress_percent: Annotated[int | None, Field(description="0-100 progress reported by the handler, if any.")]
    progress_stage: Annotated[str | None, Field(description="Human-readable description of the current step.")]
    request_ref: Annotated[str | None, Field(description="Optional reference to request data stored elsewhere.")]
    result_ref: Annotated[str | None, Field(description="Optional reference to result data stored elsewhere.")]
    attempt_count: Annotated[int, Field(description="Number of execution attempts started so far.")]
    max_attempts: Annotated[int, Field(description="Attempts allowed before the job fails permanently.")]
    cancel_requested: Annotated[bool, Field(description="True once cancellation was requested; a running job stops at its next checkpoint.")]
    created_at: Annotated[datetime.datetime, Field(description="When the job was submitted (UTC).")]
    started_at: Annotated[datetime.datetime | None, Field(description="When the first attempt started (UTC).")]
    finished_at: Annotated[datetime.datetime | None, Field(description="When the job reached a terminal state (UTC).")]
    error_code: Annotated[str | None, Field(description="Error code of the most recent failure.")]
    error_message: Annotated[str | None, Field(description="Error message of the most recent failure.")]


class JobAttemptView(_Contract):
    '''One execution attempt of a job.'''

    attempt_no: Annotated[int, Field(description="1-based attempt number.")]
    status: Annotated[str, Field(description="One of running, succeeded, failed, interrupted, canceled.")]
    started_at: Annotated[datetime.datetime, Field(description="Attempt start (UTC).")]
    finished_at: Annotated[datetime.datetime | None, Field(description="Attempt end (UTC).")]
    error_code: Annotated[str | None, Field(description="Error code, if the attempt failed or was interrupted.")]
    error_message: Annotated[str | None, Field(description="Error message, if the attempt failed.")]


class JobPage(_Contract):
    items: Annotated[list[JobView], Field(description="Jobs, newest first.")]
    total: Annotated[int, Field(description="Total jobs matching the filters.")]
    limit: Annotated[int, Field(description="Page size used.")]
    offset: Annotated[int, Field(description="Offset used.")]


class JobLogLineView(_Contract):
    id: Annotated[str, Field(description="Opaque, increasing line ID; pass as `after` to fetch newer lines.")]
    attempt_no: Annotated[int, Field(description="Attempt that wrote the line.")]
    ts: Annotated[datetime.datetime, Field(description="When the line was logged (UTC).")]
    message: Annotated[str, Field(description="Log text.")]


class JobLogPage(_Contract):
    lines: Annotated[list[JobLogLineView], Field(description="Log lines, oldest first.")]
    last_id: Annotated[str | None, Field(description="ID of the last line returned (or the `after` given if none).")]


class JobAccepted(_Contract):
    '''Returned with HTTP 202 when a job is queued.'''

    job_id: Annotated[str, Field(description="ID of the queued job.")]
    status: Annotated[str, Field(description="Initial status (normally `queued`).")]
    status_url: Annotated[str, Field(description="URL to poll for this job's status.")]


# --------------------------------------------------------------------------- media job requests

_PATH_DESC = "Folder on disk, starting with the library name (`.` for every library)."
_IN_GALLERY = "Take the folder as a gallery path and work on what the gallery shows in it, wherever that is on disk."


class ReindexRequest(_Contract):
    '''Rescan a directory tree into the media index, including the text subtitles embedded in its videos.'''

    path: Annotated[str, Field(description=_PATH_DESC)] = "."
    in_gallery: Annotated[bool, Field(description=_IN_GALLERY)] = False
    extract_subtitles: Annotated[
        bool,
        Field(
            description="Ignored: embedded text subtitles are always read into MongoDB. Still accepted from older clients."
        ),
    ] = True
    overwrite_subtitles: Annotated[
        bool,
        Field(description="Re-extract subtitle data that was already stored in MongoDB."),
    ] = False
    subtitle_workers: Annotated[
        int,
        Field(ge=1, le=16, description="Concurrent subtitle extraction processes."),
    ] = 2


class ThumbnailsRequest(_Contract):
    '''Generate animated GIF thumbnails for every video under a directory.'''

    path: Annotated[str, Field(description=_PATH_DESC)] = "."
    in_gallery: Annotated[bool, Field(description=_IN_GALLERY)] = False
    overwrite: Annotated[bool, Field(description="Regenerate thumbnails that already exist.")] = False
    workers: Annotated[int | None, Field(ge=1, le=16, description="Concurrent ffmpeg processes; null uses the `thumb_workers` setting.")] = None


class CleanupRequest(_Contract):
    '''Find (and optionally delete) empty, unprobable, or duplicate videos under a directory.'''

    path: Annotated[str, Field(description=_PATH_DESC)] = "."
    delete_empty: Annotated[bool, Field(description="Include zero-byte video files.")] = False
    delete_unprobable: Annotated[bool, Field(description="Include videos ffprobe cannot read.")] = False
    delete_duplicates: Annotated[bool, Field(description="Include byte-identical videos in the same directory (keeps the longest path).")] = False
    dry_run: Annotated[bool, Field(description="Only report what would be deleted. Set false to actually delete.")] = True

    @model_validator(mode="after")
    def _something_selected(self) -> CleanupRequest:
        if not (self.delete_empty or self.delete_unprobable or self.delete_duplicates):
            raise ValueError("Select at least one of delete_empty, delete_unprobable, delete_duplicates.")
        return self


class ConvertMp4Request(_Contract):
    '''Convert non-MP4 videos under a directory to MP4 alongside the originals.'''

    path: Annotated[str, Field(description=_PATH_DESC)] = "."


class MoveRequest(_Contract):
    '''Move a directory's contents into the gallery, then rescan the destination.'''

    source: Annotated[str, Field(description="Absolute source directory; must be inside a configured copy source root.")]
    dest: Annotated[str, Field(description="Destination directory, starting with the library name; created if missing.")]
    workers: Annotated[int, Field(ge=1, le=32, description="Files transferred concurrently.")] = 4


class MoveItemRequest(_Contract):
    '''Move or rename one file or folder on disk within the libraries, then rescan both locations.'''

    path: Annotated[str, Field(description="File or folder to move, starting with the library name.")]
    dest: Annotated[str, Field(description="Destination folder, starting with the library name; missing folders are created.")]
    name: Annotated[str | None, Field(description="Name the item gets in the destination folder; defaults to its current name.")] = None
    merge_into_dest: Annotated[bool, Field(description="Merge a folder's contents into `dest` itself (e.g. a whole library) instead of moving it to `dest/name`.")] = False
    workers: Annotated[int, Field(ge=1, le=32, description="Files transferred concurrently when moving a folder.")] = 4

    @field_validator("name")
    @classmethod
    def _plain_name(cls, name: str | None) -> str | None:
        if name is not None and (name in {"", ".", ".."} or "/" in name or "\0" in name):
            raise ValueError("name must be a single file or folder name.")
        return name

    @model_validator(mode="after")
    def _merge_without_name(self) -> MoveItemRequest:
        if self.merge_into_dest and self.name is not None:
            raise ValueError("Give either name or merge_into_dest, not both.")
        return self


class DeleteItemRequest(_Contract):
    '''Permanently delete one file or folder (and everything in it) from disk, then rescan its parent.'''

    path: Annotated[str, Field(description="File or folder to delete, starting with the library name.")]


class ApplyLayoutRequest(_Contract):
    '''Move the files on disk to where they are in the gallery, and optionally delete the removed ones.'''

    library: Annotated[str | None, Field(description="Only what the gallery shows in this library, and removed files on its disk folder. Null for all.")] = None
    fingerprint: Annotated[str, Field(description="`fingerprint` of the plan that was reviewed. Refused if the plan is different by now.")]
    delete_removed: Annotated[bool, Field(description="Also delete the files of items that were removed from the gallery. This can't be undone.")] = False
    confirm_deletions: Annotated[int | None, Field(ge=1, description="With `delete_removed`: the number of files that will be deleted, as confirmation.")] = None

    @model_validator(mode="after")
    def _confirmed(self) -> ApplyLayoutRequest:
        if self.delete_removed and self.confirm_deletions is None:
            raise ValueError("Set confirm_deletions to the number of files that will be deleted.")
        if self.confirm_deletions is not None and not self.delete_removed:
            raise ValueError("confirm_deletions is only used with delete_removed.")
        return self


class MontageRequest(_Contract):
    '''Build one montage video from random clips of the videos found in the sources, optionally limited to a creation date range.'''

    sources: Annotated[list[str], Field(min_length=1, description="Absolute directories to search recursively; each must be inside a library or a configured copy source root.")]
    start: Annotated[datetime.datetime | None, Field(description="Earliest `creation_time` tag to include (naive values are UTC). Omit for no lower bound.")] = None
    end: Annotated[datetime.datetime | None, Field(description="Latest `creation_time` tag to include (naive values are UTC). Omit for no upper bound.")] = None
    output: Annotated[str, Field(description="Output `.mp4` path, starting with the library name.")]
    name_contains: Annotated[str | None, Field(description="Only consider files whose name contains this text (e.g. `GX` for GoPro).")] = None
    width: Annotated[int, Field(ge=16, le=7680, description="Output width in pixels.")] = 1920
    height: Annotated[int, Field(ge=16, le=4320, description="Output height in pixels.")] = 1080
    fps: Annotated[int, Field(ge=1, le=240, description="Output frames per second.")] = 30
    clip_ratio: Annotated[float | None, Field(gt=0, description="Alternative to `target_duration`: seconds of source video per clip (90 with 2 s clips is about 45x shorter).")] = None
    target_duration: Annotated[float | None, Field(gt=0, description="Desired montage length in seconds; clips are shared across videos in proportion to their length. Defaults to 600 unless `clip_ratio` is given.")] = 600
    clip_duration: Annotated[float, Field(gt=0, le=600, description="Length of each clip in seconds.")] = 2.0
    random_seed: Annotated[int, Field(description="Seed for clip selection.")] = 0
    max_clips_per_video: Annotated[int | None, Field(ge=1, description="Cap on clips taken from one video.")] = None
    max_total_clips: Annotated[int | None, Field(ge=1, description="Cap on clips in the montage.")] = None
    shuffle_clips: Annotated[bool, Field(description="Shuffle clip order instead of keeping chronological order.")] = False
    use_cuda: Annotated[bool, Field(description="Use CUDA acceleration.")] = False
    workers: Annotated[int, Field(ge=1, le=16, description="Concurrent clip encodes; each is multithreaded and uses substantial memory at high resolutions.")] = 2
    overwrite: Annotated[bool, Field(description="Replace the output file if it exists.")] = False

    @model_validator(mode="before")
    @classmethod
    def _default_sampling(cls, data: object) -> object:
        if isinstance(data, dict) and data.get("clip_ratio") is not None and "target_duration" not in data:
            return {**data, "target_duration": None}
        return data

    @model_validator(mode="after")
    def _valid_range(self) -> MontageRequest:
        if self.start and self.end and self.start > self.end:
            raise ValueError("start must not be after end.")
        if (self.clip_ratio is None) == (self.target_duration is None):
            raise ValueError("Give exactly one of target_duration or clip_ratio.")
        if not self.output.lower().endswith(".mp4"):
            raise ValueError("output must end in .mp4.")
        return self


class CompilationRequest(_Contract):
    '''Join whole gallery videos end to end, in the order given, into one video. Nothing is cut, cropped or skipped.'''

    sources: Annotated[list[str], Field(min_length=2, max_length=1000, description="Videos to join, in playback order, starting with the library name. A video may appear more than once.")]
    output: Annotated[str, Field(description="Output `.mp4` path, starting with the library name; must not be one of the sources.")]
    resolution: Annotated[Literal["first", "largest", "custom"], Field(description="Output size: that of the first video, that of the largest video, or `width` x `height`. Videos of another shape are fitted with black bars.")] = "first"
    width: Annotated[int | None, Field(ge=16, le=7680, multiple_of=2, description="Output width in pixels, only with `resolution: custom`.")] = None
    height: Annotated[int | None, Field(ge=16, le=4320, multiple_of=2, description="Output height in pixels, only with `resolution: custom`.")] = None
    fps: Annotated[float | None, Field(ge=1, le=240, description="Output frames per second. Omit for the highest rate among the videos, so no frames are dropped.")] = None
    crf: Annotated[int, Field(ge=0, le=40, description="H.264 quality when re-encoding; lower is better and larger. 18 is visually lossless.")] = 18
    allow_copy: Annotated[bool, Field(description="Join without re-encoding (no quality loss) when every video has exactly the same format and the output size and rate match it.")] = True
    use_cuda: Annotated[bool, Field(description="Re-encode with NVIDIA hardware acceleration.")] = False
    overwrite: Annotated[bool, Field(description="Replace the output file if it exists.")] = False

    @model_validator(mode="after")
    def _valid_output(self) -> CompilationRequest:
        if not self.output.lower().endswith(".mp4"):
            raise ValueError("output must end in .mp4.")
        given = (self.width is not None, self.height is not None)
        if given != ((True, True) if self.resolution == "custom" else (False, False)):
            raise ValueError("Give both width and height with resolution `custom`, and neither otherwise.")
        return self


class OpticalFlowRequest(_Contract):
    '''Run a particle simulation for one video using estimated dense optical flow.

    By default, flow is kept in a temporary workspace and removed after the job. Enable `cache_flow` to keep
    per-frame results for reuse and resume.
    '''

    video: Annotated[str, Field(description="Absolute path of the video; must be inside a library or a configured copy source root.")]
    max_frames: Annotated[int | None, Field(ge=1, description="Only process the first this many frame pairs. Omit for the whole video.")] = None
    algorithm: Annotated[Literal["raft", "dis", "farneback"], Field(description="`raft` is the most accurate (deep learning, GPU recommended), `dis` is fast on CPU, `farneback` is classical.")] = "dis"
    step: Annotated[int, Field(ge=1, le=600, description="Estimate flow between frames this many apart.")] = 1
    cache_height: Annotated[int, Field(ge=0, le=4320, description="Store flow downscaled to this many rows to keep the cache small; 0 stores full resolution. Part of the cache key.")] = 360
    dis_preset: Annotated[Literal["ultrafast", "fast", "medium"], Field(description="Speed/quality preset of `dis`.")] = "medium"
    raft_max_height: Annotated[int, Field(ge=16, le=2160, description="`raft` runs on frames downscaled to at most this height; GPU memory grows with the square of it.")] = 360
    raft_variant: Annotated[Literal["small", "large"], Field(description="`large` is more accurate and needs more memory.")] = "small"
    raft_flow_updates: Annotated[int | None, Field(ge=1, le=64, description="`raft` refinement iterations; the model default if omitted. More is slower, not larger in memory.")] = None
    cache_flow: Annotated[bool, Field(description="Keep intermediate flow files after the job so later runs can reuse them.")] = False
    recompute: Annotated[bool, Field(description="Ignore cached flow for the selected pairs and overwrite it when `cache_flow` is enabled.")] = False
    cache_dir: Annotated[str | None, Field(description="Absolute folder to cache flow in when `cache_flow` is enabled, created if missing; must be inside the server's default flow cache folder, a library or a copy source root. Omit for the server default.")] = None

    overlay_output: Annotated[str | None, Field(description="Write the overlay video (flow drawn over the source) to this `.mp4` path, starting with the library name.")] = None
    overlay_overwrite: Annotated[bool, Field(description="Replace the overlay output if it already exists.")] = False
    side_by_side: Annotated[bool, Field(description="Overlay video: show the original frame next to the overlay.")] = False
    alpha: Annotated[float, Field(ge=0, le=1, description="Overlay video: opacity of the flow color layer.")] = 0.5
    max_flow: Annotated[float | None, Field(gt=0, description="Overlay video: flow in pixels that maps to full brightness. Default 2% of the width per step.")] = None
    arrow_every: Annotated[int, Field(ge=0, le=512, description="Overlay video: arrow grid spacing in pixels; 0 disables arrows.")] = 48
    arrow_scale: Annotated[float, Field(gt=0, le=50, description="Overlay video: arrow length multiplier.")] = 3.0

    particles_output: Annotated[str | None, Field(description="Write the particle video (particles drifting with the flow on black) to this `.mp4` path, starting with the library name.")] = None
    particles_overwrite: Annotated[bool, Field(description="Replace the particle output if it already exists.")] = False
    particle_count: Annotated[int, Field(ge=1, le=100_000, description="Particle video: number of particles.")] = 4000
    particle_lifetime: Annotated[int, Field(ge=1, le=10_000, description="Particle video: frames before a particle respawns elsewhere.")] = 90
    particle_fade: Annotated[float, Field(ge=0, lt=1, description="Particle video: fraction of the previous frame kept each frame; higher gives longer trails.")] = 0.85
    particle_substeps: Annotated[int, Field(ge=1, le=32, description="Particle video: integration steps per frame of flow.")] = 4
    particle_seed: Annotated[int, Field(description="Particle video: seed for particle placement.")] = 0
    particle_white: Annotated[bool, Field(description="Particle video: draw white instead of coloring by direction.")] = False
    particle_height: Annotated[int, Field(ge=0, le=4320, description="Particle video: output height keeping the aspect ratio; 0 uses the source size.")] = 720
    particle_motion: Annotated[Literal["velocity", "acceleration"], Field(description="Particle video: use flow as direct velocity, or add flow to retained particle velocity as acceleration.")] = "velocity"
    particle_keep_audio: Annotated[bool, Field(description="Particle video: retain the source video's audio when it has an audio stream.")] = True
    particle_overlay: Annotated[bool, Field(description="Particle video: draw particles over the source video instead of a black background.")] = False
    overwrite: Annotated[bool, Field(description="Legacy compatibility flag retained for older clients; when true, replace both enabled outputs.")] = False

    @model_validator(mode="after")
    def _valid_outputs(self) -> OpticalFlowRequest:
        outputs = [o for o in (self.overlay_output, self.particles_output) if o is not None]
        for output in outputs:
            if not output.lower().endswith(".mp4"):
                raise ValueError("Outputs must end in .mp4.")
        if len({os.path.normpath(o) for o in outputs}) < len(outputs):
            raise ValueError("overlay_output and particles_output must be different files.")
        return self


class TranscribeRequest(_Contract):
    """Transcribe one video, or every video in a gallery directory, into the media index.

    Source videos are only modified when `embed` is set.
    """

    video: Annotated[
        str | None,
        Field(description="Absolute path of one gallery video to transcribe. Mutually exclusive with `directory`."),
    ] = None
    directory: Annotated[
        str | None,
        Field(description="Folder whose videos should be transcribed: an absolute path in a library, or a gallery path with `in_gallery`. Mutually exclusive with `video`."),
    ] = None
    in_gallery: Annotated[bool, Field(description=_IN_GALLERY)] = False
    recursive: Annotated[
        bool,
        Field(description="Include videos in subdirectories when `directory` is used."),
    ] = True
    model: Annotated[
        Literal["tiny", "base", "small", "medium", "large", "turbo"],
        Field(description="OpenAI Whisper model to load on the worker."),
    ] = "turbo"
    language: Annotated[
        str | None,
        Field(
            min_length=2,
            max_length=32,
            description="Whisper language code or name. Omit for automatic detection.",
        ),
    ] = None

    embed: Annotated[
        bool,
        Field(
            description="Also write the transcript into each source video as a subtitle track (MP4, MOV and MKV only). "
            "Reuses a stored transcript made with the same model."
        ),
    ] = False
    overwrite: Annotated[
        bool,
        Field(description="Run Whisper even for videos that already have embedded subtitles or a stored transcript."),
    ] = False

    @field_validator("video")
    @classmethod
    def _absolute_video(cls, video: str | None) -> str | None:
        if video is None:
            return None
        if not os.path.isabs(video):
            raise ValueError("video must be an absolute path inside a library.")
        return video

    @model_validator(mode="after")
    def _one_source(self) -> TranscribeRequest:
        if (self.video is None) == (self.directory is None):
            raise ValueError("Give exactly one of video or directory.")
        if self.in_gallery and self.directory is None:
            raise ValueError("in_gallery is only used with directory.")
        if self.directory is not None and not self.in_gallery and not os.path.isabs(self.directory):
            raise ValueError("directory must be an absolute path inside a library.")
        if self.video is not None:
            allowed = (".mp4", ".mov", ".mkv") if self.embed else VIDEO_FILE_EXTENSIONS
            if os.path.splitext(self.video)[1].lower() not in allowed:
                raise ValueError(f"video must end in one of: {', '.join(allowed)}.")
        return self

    @field_validator("language")
    @classmethod
    def _trim_language(cls, language: str | None) -> str | None:
        if language is None:
            return None
        language = language.strip()
        if not language:
            raise ValueError("language must not be blank.")
        return language


# --------------------------------------------------------------------------- media job views

class MediaJobView(_Contract):
    '''A job together with its media-specific parameters and results.'''

    job: Annotated[JobView, Field(description="Generic lifecycle state.")]
    kind: Annotated[str, Field(description="Short task name: reindex, thumbnails, cleanup, convert_mp4, move, move_item, delete_item, montage, compilation, optical_flow, transcribe, apply_layout, studio.")]
    target: Annotated[str | None, Field(description="Target folder on disk (in the gallery if the parameters say `in_gallery`), starting with the library name.")]
    params: Annotated[dict[str, JsonValue], Field(description="Parameters the job was submitted with.")]
    result: Annotated[dict[str, JsonValue] | None, Field(description="Handler-written result summary, once available.")]
    attempts: Annotated[list[JobAttemptView], Field(description="Execution attempts, oldest first.")]


class MediaJobPage(_Contract):
    items: Annotated[list[MediaJobView], Field(description="Media jobs, newest first.")]
    total: Annotated[int, Field(description="Total jobs matching the filters.")]
    limit: Annotated[int, Field(description="Page size used.")]
    offset: Annotated[int, Field(description="Offset used.")]


class JobConfigView(_Contract):
    '''Server capabilities the jobs UI needs.'''

    copy_source_roots: Annotated[list[str], Field(description="Directories that move jobs may read from (a site setting). Empty disables move jobs.")]
    worker_enabled: Annotated[bool, Field(description="Whether this server process runs a job worker.")]
    flow_cache_path: Annotated[str, Field(description="Default folder particle-simulation jobs keep computed flow in when caching is enabled.")]
