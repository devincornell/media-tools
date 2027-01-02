from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class VideoSummary(_Contract):
    '''A single indexed video shown on a directory page.'''

    vid_path_rel: Annotated[str, Field(description="Gallery path, starting with the library name; also the `/video/{path}` URL suffix.")]
    file_name: Annotated[str, Field(description="Name in the gallery, including the extension.")]
    absolute_path: Annotated[str, Field(description="Absolute filesystem path of the indexed video.")]
    disk_path: Annotated[str, Field(description="Where the file is on disk, as `<library>/<path>`; jobs take this path. Differs from the gallery path once either was changed.")]
    thumb_exists: Annotated[bool, Field(description="Whether a GIF thumbnail exists for `hash` under the thumbnail directory.")]
    idx: Annotated[str, Field(description="HTML-safe identifier derived from the file name.")]
    vid_title: Annotated[str, Field(description="Human-readable title derived from the file name.")]
    vid_size: Annotated[int, Field(description="File size in bytes.")]
    vid_size_str: Annotated[str, Field(description="Human-readable file size.")]
    duration: Annotated[float, Field(description="Duration in seconds.")]
    duration_str: Annotated[str, Field(description="Human-readable duration.")]
    res_str: Annotated[str, Field(description="Resolution as `WIDTHxHEIGHT`, or empty if unknown.")]
    format_name: Annotated[str, Field(description="Detected container format name.")]
    format_long_name: Annotated[str, Field(description="Human-readable detected container format.")]
    video_codec: Annotated[str, Field(description="Primary video codec name, or empty if unavailable.")]
    audio_codec: Annotated[str, Field(description="Primary audio codec name, or empty if the video has no audio.")]
    pixel_format: Annotated[str, Field(description="Primary video pixel format, or empty if unavailable.")]
    frame_rate_str: Annotated[str, Field(description="Average frame rate as a readable decimal, or empty if unavailable.")]
    bit_rate_str: Annotated[str, Field(description="Overall bitrate as a readable rate, or empty if unavailable.")]
    stream_count: Annotated[int, Field(description="Number of streams detected in the container.")]
    modified_ts: Annotated[float, Field(description="File modification time as a POSIX timestamp.")]
    modified: Annotated[str, Field(description="File modification time formatted for display.")]
    aspect: Annotated[float, Field(description="Width divided by height; 1.0 if unknown.")]
    hash: Annotated[str, Field(description="Index hash of the video file; key into the video index and `/thumb/{hash}` URL.")]
    is_clip: Annotated[bool, Field(description="True if the duration is below the server's configured clip threshold.")]
    created_ts: Annotated[float | None, Field(description="Creation time from container tags as a POSIX timestamp, if available.")]
    created: Annotated[str | None, Field(description="Creation time formatted as `YYYY-MM-DD HH:MM:SS`, if available.")]
    is_favorite: Annotated[bool, Field(description="Whether the video is starred.")] = False
    has_subtitles: Annotated[bool, Field(description="Whether a transcript is available: embedded subtitles, or a Whisper transcript stored in the database.")] = False


class SubtitleCue(_Contract):
    '''One timed text cue from a subtitle track.'''

    start: Annotated[float, Field(ge=0, description="Cue start time in seconds.")]
    end: Annotated[float, Field(ge=0, description="Cue end time in seconds.")]
    text: Annotated[str, Field(description="Subtitle text, with display tags removed.")]


class SubtitleTrack(_Contract):
    '''One text subtitle track: a stream embedded in the video, or a Whisper transcript kept only in the database.'''

    index: Annotated[int, Field(description="Absolute ffprobe stream index; -1 for a Whisper transcript that is stored only in the database.")]
    title: Annotated[str, Field(description="Display title for the subtitle track.")]
    language: Annotated[str, Field(description="Language tag from the stream metadata, if available.")]
    codec: Annotated[str, Field(description="Embedded subtitle codec name; `whisper` for a transcript stored only in the database.")]
    is_default: Annotated[bool, Field(description="Whether the container marks the track as default.")]
    is_forced: Annotated[bool, Field(description="Whether the container marks the track as forced.")]
    cues: Annotated[list[SubtitleCue], Field(description="Timed text cues extracted from the subtitle track.")] = Field(
        default_factory=list
    )
    webvtt: Annotated[
        str | None,
        Field(
            description="Complete WebVTT payload when it was extracted during indexing; omitted for live metadata-only discovery."
        ),
    ] = None


class SubtitleTrackPage(_Contract):
    '''Text subtitle tracks available for a video.'''

    items: Annotated[list[SubtitleTrack], Field(description="Embedded text subtitle tracks and any stored Whisper transcript.")]


class TranscriptsRequest(_Contract):
    '''Videos whose stored transcripts to combine into one text.'''

    paths: Annotated[list[str], Field(min_length=1, max_length=10_000, description="Gallery paths of videos, or of folders to include every video beneath them, in the order to combine them.")]


class CombinedTranscripts(_Contract):
    '''The stored transcripts of several videos as one text.'''

    text: Annotated[str, Field(description="Each transcript below a `=== path ===` heading, one line per cue; empty if there are none.")]
    num_videos: Annotated[int, Field(description="Number of videos whose transcript is in `text`.")]
    without_transcript: Annotated[list[str], Field(description="Videos left out because no transcript is stored for them, and requested paths without any indexed video.")]


class ImageSummary(_Contract):
    '''A single indexed image shown on a directory page.'''

    img_path_rel: Annotated[str, Field(description="Gallery path, starting with the library name; also the `/file/{path}` URL suffix.")]
    title: Annotated[str, Field(description="Human-readable title derived from the file name.")]
    aspect: Annotated[float, Field(description="Width divided by height; 1.0 if unknown.")]


class SubdirectorySummary(_Contract):
    '''A direct subdirectory of the directory being displayed.'''

    page_path_rel: Annotated[str, Field(description="Gallery path of the folder, starting with the library name; also the `/page/{path}` URL suffix.")]
    idx: Annotated[str, Field(description="HTML-safe identifier derived from the directory name.")]
    name: Annotated[str, Field(description="Human-readable directory name.")]
    num_vids: Annotated[int, Field(description="Number of videos in this subdirectory and all descendants.")]
    num_imgs: Annotated[int, Field(description="Number of images in this subdirectory and all descendants.")]
    num_other: Annotated[int, Field(description="Number of other files in this subdirectory and all descendants.")]
    num_subpages: Annotated[int, Field(description="Number of direct child directories of this subdirectory.")]
    total_size: Annotated[int, Field(description="Combined size in bytes of every file in this subdirectory and all descendants.")]
    total_duration: Annotated[float, Field(description="Combined duration in seconds of every indexed video in this subdirectory and all descendants.")]
    subfolder_thumbs_all: Annotated[list[str], Field(description="Video hashes, recursively under this subdirectory, that have a thumbnail.")]
    is_favorite: Annotated[bool, Field(description="Whether the folder is starred.")] = False


class DirectoryPage(_Contract):
    '''Everything needed to display one indexed directory.'''

    page_path_rel: Annotated[str, Field(description="Gallery path of the folder, starting with the library name (`.` for the list of libraries).")]
    flattened: Annotated[bool, Field(description="Whether this page lists files from the folder and all descendants instead of only direct children.")] = False
    directory_paths: Annotated[list[str], Field(description="Absolute folders on disk whose new files appear in this folder (all libraries at the top level). The first one receives files made for it, and may not exist yet.")]
    disk_folder: Annotated[str, Field(description="The first of `directory_paths` as `<library>/<path>`, for jobs and uploads; `.` at the top level.")]
    idx: Annotated[str, Field(description="HTML-safe identifier derived from the directory name.")]
    name: Annotated[str, Field(description="Human-readable directory name.")]
    files_size_str: Annotated[str, Field(description="Human-readable total size of videos and images directly in this directory.")]
    vids: Annotated[list[VideoSummary], Field(description="Videos in this directory at or above the clip threshold, favorites first, then sorted by name.")]
    clips: Annotated[list[VideoSummary], Field(description="Videos in this directory shorter than the clip threshold, favorites first, then sorted by name.")]
    images: Annotated[list[ImageSummary], Field(description="Images in this directory, sorted by name.")]
    subpages: Annotated[list[SubdirectorySummary], Field(description="Direct subdirectories, favorites first, then sorted by name.")]
    num_vids: Annotated[int, Field(description="Number of indexed videos directly in this directory, including any missing from the video index.")]
    num_imgs: Annotated[int, Field(description="Number of images directly in this directory.")]
    num_subpages: Annotated[int, Field(description="Number of direct subdirectories.")]


class PathList(_Contract):
    '''A list of paths, starting with the library name.'''

    paths: Annotated[list[str], Field(description="Paths, starting with the library name.")]


class StreamSource(_Contract):
    '''One video a random-clip stream can sample from.'''

    path: Annotated[str, Field(description="Video path, starting with the library name (serve it from `/video/{path}`).")]
    duration: Annotated[float, Field(description="Length in seconds.")]


class StreamSources(_Contract):
    '''Browser-playable videos in a folder and all its subfolders.'''

    folder: Annotated[str, Field(description="Folder, starting with the library name (`.` for every library).")]
    items: Annotated[list[StreamSource], Field(description="Videos with a known duration.")]
    total_duration: Annotated[float, Field(description="Sum of all durations in seconds.")]


class FavoriteState(_Contract):
    '''Favorite status of one video.'''

    file_hash: Annotated[str, Field(description="Index hash of the video.")]
    is_favorite: Annotated[bool, Field(description="Whether the video is starred after the request.")]


class FolderFavoriteState(_Contract):
    '''Favorite status of one folder.'''

    path: Annotated[str, Field(description="Folder path, starting with the library name.")]
    is_favorite: Annotated[bool, Field(description="Whether the folder is starred after the request.")]


class ErrorResponse(_Contract):
    '''Error body returned by the API for non-2xx responses.'''

    detail: Annotated[str, Field(description="Human-readable error message.")]
