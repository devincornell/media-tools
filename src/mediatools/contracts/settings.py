from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr

FolderPath = Annotated[str, Field(min_length=1, max_length=4096)]
ThumbWidth = Annotated[int, Field(ge=64, le=1920)]
ThumbDuration = Annotated[float, Field(ge=0.5, le=60, allow_inf_nan=False)]
ThumbFps = Annotated[int, Field(ge=1, le=30)]
ThumbWorkers = Annotated[int, Field(ge=1, le=16)]
MaxClipDuration = Annotated[float, Field(ge=0, allow_inf_nan=False)]
WorkerConcurrency = Annotated[int, Field(ge=1, le=64)]
JobLeaseSeconds = Annotated[float, Field(ge=5, le=3600, allow_inf_nan=False)]


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SettingsValues(_Contract):
    '''The site settings, apart from secrets.'''

    thumb_path: Annotated[str, Field(description="Folder that generated thumbnails are kept in.")]
    thumb_width: Annotated[int, Field(description="Width of new thumbnails in pixels. The height follows from the video.")]
    thumb_duration: Annotated[float, Field(description="Seconds that new thumbnails take to play the whole video.")]
    thumb_fps: Annotated[int, Field(description="Frames per second of new thumbnails.")]
    thumb_workers: Annotated[int, Field(description="Videos that one thumbnails job processes at once, unless the job says otherwise.")]
    max_clip_duration: Annotated[float, Field(description="Videos shorter than this many seconds are listed as clips.")]
    copy_source_roots: Annotated[list[str], Field(description="Folders outside the libraries that jobs may move files from. Empty disables move jobs.")]
    flow_cache_path: Annotated[str, Field(description="Folder used when particle-simulation jobs are configured to keep computed flow.")]
    worker_concurrency: Annotated[int, Field(description="Jobs that one worker runs at once.")]
    job_lease_seconds: Annotated[float, Field(description="Seconds without a sign of life after which another worker may resume a job.")]
    auth_required: Annotated[bool, Field(description="Whether all non-login requests require a valid local-user session.")]


class SettingsUpdate(_Contract):
    '''Settings to change. Omitted settings stay as they are; null restores the default.'''

    thumb_path: Annotated[FolderPath | None, Field(description="Absolute path. Created if only the last folder is missing. Existing thumbnails are not moved.")] = None
    thumb_width: Annotated[ThumbWidth | None, Field(description="Pixels. Existing thumbnails keep their size until they are regenerated.")] = None
    thumb_duration: Annotated[ThumbDuration | None, Field(description="Seconds. Existing thumbnails are not changed.")] = None
    thumb_fps: Annotated[ThumbFps | None, Field(description="Frames per second. Existing thumbnails are not changed.")] = None
    thumb_workers: Annotated[ThumbWorkers | None, Field(description="Videos that one thumbnails job processes at once.")] = None
    max_clip_duration: Annotated[MaxClipDuration | None, Field(description="Seconds; 0 lists nothing as a clip.")] = None
    copy_source_roots: Annotated[list[FolderPath] | None, Field(max_length=100, description="Absolute paths of existing folders.")] = None
    flow_cache_path: Annotated[FolderPath | None, Field(description="Absolute path. Created if only the last folder is missing. Existing data is not moved.")] = None
    worker_concurrency: Annotated[WorkerConcurrency | None, Field(description="Jobs that one worker runs at once.")] = None
    job_lease_seconds: Annotated[JobLeaseSeconds | None, Field(description="Seconds.")] = None
    gemini_api_key: Annotated[SecretStr | None, Field(max_length=500, description="Stored in the database and never returned.")] = None
    auth_required: Annotated[bool | None, Field(description="Require local-user sessions. Create an administrator before enabling it.")] = None


class ServerInfo(_Contract):
    '''How this server process was started. These can't be changed while it runs.'''

    run_worker: Annotated[bool, Field(description="Whether this process also runs jobs.")]
    allowed_roots: Annotated[list[str], Field(description="Folders that libraries and folder settings must be inside of (or equal to). `/` means any folder.")]


class SettingsView(_Contract):
    values: Annotated[SettingsValues, Field(description="Settings in effect.")]
    defaults: Annotated[SettingsValues, Field(description="What each setting is when it is not set.")]
    unavailable: Annotated[list[str], Field(description="Configured folders that can't be read right now (e.g. on an unplugged drive).")]
    gemini_api_key_source: Annotated[Literal["settings", "environment"] | None, Field(description="Where the Gemini API key comes from; null when there is none.")]
    server: Annotated[ServerInfo, Field(description="Fixed when the server starts.")]


class FlowCacheClearView(_Contract):
    '''Summary of files removed from the configured particle-simulation cache.'''

    path: Annotated[str, Field(description="Configured cache folder, which is retained.")]
    files: Annotated[int, Field(ge=0, description="Files or symlinks removed.")]
    directories: Annotated[int, Field(ge=0, description="Subdirectories removed.")]
    bytes: Annotated[int, Field(ge=0, description="Bytes occupied by files that were removed.")]


class CollectionView(_Contract):
    '''One MongoDB collection.'''

    name: Annotated[str, Field(description="Collection name.")]
    description: Annotated[str | None, Field(description="What the application keeps in it; null if it is not one of its own.")]
    documents: Annotated[int, Field(description="Number of documents.")]
    size: Annotated[int, Field(description="Uncompressed bytes of all documents.")]
    disk_size: Annotated[int, Field(description="Bytes on disk, including indexes.")]


class DatabaseView(_Contract):
    '''The MongoDB database behind the site.'''

    name: Annotated[str, Field(description="Database name.")]
    servers: Annotated[list[str], Field(description="Connected MongoDB servers as `host:port`, without credentials.")]
    version: Annotated[str, Field(description="MongoDB version.")]
    collections: Annotated[list[CollectionView], Field(description="Collections sorted by name.")]


class DocumentPage(_Contract):
    '''Documents of one collection in `_id` order. Long values are shortened and secrets are hidden.'''

    collection: Annotated[str, Field(description="Collection name.")]
    total: Annotated[int, Field(description="Number of matching documents.")]
    documents: Annotated[list[dict[str, JsonValue]], Field(description="The documents, with dates and other MongoDB types as text.")]
