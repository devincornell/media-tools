'''Video projects: clips cut from gallery videos, lined up with music and rendered into one video.'''
from __future__ import annotations

import datetime
import itertools
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from ..video.ffmpeg.filtergraph import GraphParam
from ..video.speed_curve import MAX_SPEED, MIN_SPEED, CurvePoint, SpeedCurve
from .gallery import VideoSummary

MAX_CLIPS = 1_000
MAX_MUSIC = 50
MIN_CLIP_SECONDS = 0.04

ItemId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,40}$")]
ProjectName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Fit = Literal["contain", "cover", "blur"]
Seconds = Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False)]
Fade = Annotated[float, Field(ge=0, le=60, allow_inf_nan=False)]
Volume = Annotated[float, Field(ge=0, le=2, allow_inf_nan=False, description="1 leaves the sound as it is.")]
EffectValue = Annotated[float, Field(allow_inf_nan=False)] | Annotated[str, StringConstraints(max_length=4000)]


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SpeedPoint(_Contract):
    '''The playback speed at one moment of the source video.'''

    at: Annotated[Seconds, Field(description="Source time in seconds, so trimming a clip leaves its speed changes where they are in the footage.")]
    speed: Annotated[float, Field(ge=MIN_SPEED, le=MAX_SPEED, allow_inf_nan=False)]
    shape: Annotated[Literal["smooth", "linear", "hold"], Field(description="How the speed changes up to the next point; `hold` jumps there.")] = "smooth"


class ClipEffect(_Contract):
    '''One picture effect, or a saved ffstudio graph, applied to a clip.'''

    id: ItemId
    kind: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,40}$"), Field(description="An ID from `GET /api/editor/effects`, or `graph` for a saved ffstudio graph.")]
    graph_id: Annotated[str | None, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$", description="The saved graph, for `graph`.")] = None
    params: Annotated[dict[Annotated[str, StringConstraints(max_length=40)], EffectValue], Field(max_length=64)] = {}
    enabled: bool = True


class ProjectClip(_Contract):
    '''A part of a video, and how to play it.'''

    id: ItemId
    hash: Annotated[str, Field(max_length=200, description="Index hash of the video.")]
    path: Annotated[str, Field(max_length=4096, description="Gallery path where the video was last seen.")]
    start: Annotated[Seconds, Field(description="Where the clip starts in the video.")]
    end: Annotated[Seconds, Field(description="Where it ends.")]
    speed: Annotated[list[SpeedPoint], Field(min_length=1, max_length=100, description="In order of time. A single point is a constant speed.")] = [SpeedPoint(at=0, speed=1)]
    slow_motion: Annotated[Literal["repeat", "blend", "motion"], Field(description="How frames missing in slow motion are made: repeated, blended, or calculated from the movement (slow to render).")] = "repeat"
    volume: Volume = 1
    muted: bool = False
    fade_in: Annotated[Fade, Field(description="Seconds of fading in from black and silence.")] = 0
    fade_out: Annotated[Fade, Field(description="Seconds of fading out to black and silence.")] = 0
    fit: Annotated[Fit | None, Field(description="Replaces the project's `fit` for this clip.")] = None
    effects: Annotated[list[ClipEffect], Field(max_length=20, description="Applied in order.")] = []

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end - self.start < MIN_CLIP_SECONDS - 1e-9:
            raise ValueError(f"A clip must be at least {MIN_CLIP_SECONDS} seconds long.")
        if any(b.at <= a.at for a, b in itertools.pairwise(self.speed)):
            raise ValueError("Speed points must be in order of time.")
        return self

    @property
    def curve(self) -> SpeedCurve:
        return SpeedCurve.of(CurvePoint(p.at, p.speed, p.shape) for p in self.speed)

    @property
    def duration(self) -> float:
        return self.curve.duration(self.start, self.end)


class ProjectMusic(_Contract):
    '''A part of an audio file, laid under the clips.'''

    id: ItemId
    entry_id: Annotated[str, Field(max_length=64, description="Gallery entry of the file, which follows it when it is moved.")]
    path: Annotated[str, Field(max_length=4096, description="Gallery path where the file was last seen.")]
    at: Annotated[Seconds, Field(description="Where it starts in the finished video.")] = 0
    start: Annotated[Seconds, Field(description="Where the used part starts in the file.")] = 0
    end: Annotated[Seconds, Field(description="Where the used part ends.")]
    loop: Annotated[bool, Field(description="Repeat the used part until the video ends.")] = False
    volume: Volume = 1
    fade_in: Fade = 0
    fade_out: Annotated[Fade, Field(description="Seconds of fading out at its end, or at the end of the video if that is earlier.")] = 0

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end - self.start < MIN_CLIP_SECONDS - 1e-9:
            raise ValueError("The used part of the music is too short.")
        return self


class ProjectFrame(_Contract):
    '''The format of the finished video.'''

    width: Annotated[int, Field(ge=32, le=7680, multiple_of=2)] = 1920
    height: Annotated[int, Field(ge=32, le=7680, multiple_of=2)] = 1080
    fps: Annotated[float, Field(ge=1, le=120, allow_inf_nan=False)] = 30
    fit: Annotated[Fit, Field(description="How videos of another shape fill the frame: with black bars, cropped, or over a blurred copy.")] = "contain"


class ProjectDoc(_Contract):
    '''Everything that is edited in a project.'''

    frame: ProjectFrame = ProjectFrame()
    clip_volume: Annotated[Volume, Field(description="Applied to the sound of all clips, on top of their own volume.")] = 1
    clips: Annotated[list[ProjectClip], Field(max_length=MAX_CLIPS, description="In playback order.")] = []
    music: Annotated[list[ProjectMusic], Field(max_length=MAX_MUSIC)] = []

    @model_validator(mode="after")
    def _check(self) -> Self:
        for items in (self.clips, self.music):
            if len({i.id for i in items}) != len(items):
                raise ValueError("Clips and music need unique IDs.")
        return self


class AudioFile(_Contract):
    '''An audio file in the gallery.'''

    entry_id: Annotated[str, Field(description="Identifies the file, wherever it is moved.")]
    name: str
    path: Annotated[str, Field(description="Gallery path; also the `/file/{path}` URL suffix.")]
    size: Annotated[int, Field(description="Bytes.")]


class ProjectSummary(_Contract):
    '''A project without its contents.'''

    id: Annotated[str, Field(description="Project ID; also the `/editor/{id}` URL suffix.")]
    name: str
    num_clips: int
    duration: Annotated[float, Field(description="Length of the finished video in seconds.")]
    cover_hashes: Annotated[list[str], Field(description="Hashes of the first (up to four) videos that have a thumbnail.")]
    created_at: datetime.datetime
    updated_at: datetime.datetime


class ProjectList(_Contract):
    items: Annotated[list[ProjectSummary], Field(description="Projects, most recently changed first.")]


class ProjectView(_Contract):
    '''A project with the media it uses.'''

    id: str
    name: str
    revision: Annotated[int, Field(description="Increases with every change; pass it back when saving.")]
    updated_at: datetime.datetime
    doc: ProjectDoc
    videos: Annotated[dict[str, VideoSummary], Field(description="The clips' videos by hash. Ones that can't be found are missing.")]
    audio: Annotated[dict[str, AudioFile], Field(description="The music files by `entry_id`. Ones that can't be found are missing.")]


class ProjectCreateRequest(_Contract):
    name: ProjectName = "Untitled project"
    paths: Annotated[list[str], Field(max_length=MAX_CLIPS, description="Gallery paths of videos, or of folders to add every video beneath them, in order.")] = []


class ProjectAddRequest(_Contract):
    paths: Annotated[list[str], Field(min_length=1, max_length=MAX_CLIPS, description="Gallery paths of videos, or of folders to add every video beneath them, in order.")]


class ProjectAdded(_Contract):
    project: ProjectSummary
    added: Annotated[int, Field(description="Clips appended to the end.")]


class ProjectRenameRequest(_Contract):
    name: ProjectName


class ProjectSaveRequest(_Contract):
    name: ProjectName
    doc: ProjectDoc
    revision: Annotated[int, Field(description="The revision these changes are based on; the save is refused if there is a newer one.")]


class ProjectSaved(_Contract):
    revision: int
    updated_at: datetime.datetime


class EditorFolder(_Contract):
    name: str
    path: str


class EditorMedia(_Contract):
    '''What a gallery folder offers for a project.'''

    path: Annotated[str, Field(description="Gallery folder (`.` for the list of libraries).")]
    folders: list[EditorFolder]
    videos: list[VideoSummary]
    truncated: Annotated[bool, Field(description="Whether there are more videos than were returned.")]


class AudioList(_Contract):
    items: Annotated[list[AudioFile], Field(description="Sorted by path.")]


class Waveform(_Contract):
    duration: Annotated[float, Field(description="Seconds.")]
    rate: Annotated[float, Field(description="Peaks per second.")]
    peaks: Annotated[list[int], Field(description="Loudest sample in each interval, 0-100. Empty if there is no sound.")]


class EffectOption(_Contract):
    value: str
    label: str


class EffectParam(_Contract):
    name: str
    label: str
    type: Literal["number", "choice", "text"]
    default: float | str
    min: float | None = None
    max: float | None = None
    step: float | None = None
    unit: str = ""
    options: list[EffectOption] = []


class EffectInfo(_Contract):
    '''A built-in effect.'''

    kind: str
    label: str
    icon: Annotated[str, Field(description="Font Awesome icon name.")]
    hint: str
    params: list[EffectParam] = []


class GraphEffect(_Contract):
    '''A saved ffstudio graph that can be applied to a clip.'''

    graph_id: str
    name: str
    description: str
    params: list[GraphParam]
    warning: Annotated[str | None, Field(description="Something in the graph that doesn't fit a clip well.")]


class EffectCatalog(_Contract):
    effects: list[EffectInfo]
    graphs: Annotated[list[GraphEffect], Field(description="Saved graphs with one input and one output.")]


class StillRequest(_Contract):
    '''Render one frame of a clip as it will be in the finished video, without its fades.'''

    clip: ProjectClip
    frame: ProjectFrame
    at: Annotated[Seconds, Field(description="Source time.")]
    height: Annotated[int, Field(ge=32, le=2160, description="Height of the returned image; the width follows from the frame.")] = 540


class ProjectRenderRequest(_Contract):
    '''Render the project as it is now. Later changes to it don't affect the job.'''

    output: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024), Field(description="Path on disk of the new `.mp4`, starting with the library name.")]
    overwrite: Annotated[bool, Field(description="Replace an existing file.")] = False
    quality: Annotated[Literal["draft", "good", "best"], Field(description="`draft` is small and quick, to check the edit.")] = "good"
    use_cuda: Annotated[bool, Field(description="Encode with NVENC.")] = False
    revision: Annotated[int | None, Field(description="Refuse if the project has changed since this revision.")] = None
