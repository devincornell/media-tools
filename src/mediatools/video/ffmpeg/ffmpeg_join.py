'''Join whole videos end to end, in a given order, without dropping any footage.

Unlike `create_compilation`, which cuts clips and skips ones that fail, every input is used in full and any
failure is an error. Clips that share one exact format are joined by copying their streams (no quality loss);
otherwise each clip is fitted to a common frame (padded, never cropped) and frame rate first.
'''
from __future__ import annotations

import dataclasses
import json
import math
import typing
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path

from .core.command import FFMPEG, FFInput, ffinput, ffoutput, run_ffmpeg_subprocess
from .core.errors import FFMPEGError, FFMPEGExecutionError, ProbeError

JoinSize = typing.Literal["first", "largest"] | tuple[int, int]

AUDIO_RATE = 48000
_COPY_VIDEO_CODECS = {"h264", "hevc"}
_COPY_AUDIO_CODECS = {None, "aac"}
_STANDARD_RATES = [
    Fraction(24000, 1001), Fraction(24), Fraction(25), Fraction(30000, 1001), Fraction(30), Fraction(48),
    Fraction(50), Fraction(60000, 1001), Fraction(60), Fraction(120000, 1001), Fraction(120),
]


class JoinMismatchError(FFMPEGError):
    '''The joined file does not contain all of the footage it should.'''


@dataclasses.dataclass(frozen=True)
class JoinClip:
    path: Path
    duration: float
    width: int  # as displayed: rotation and pixel aspect ratio applied
    height: int
    fps: Fraction
    frames: int | None  # None when the container doesn't record it
    video_codec: str
    audio_codec: str | None
    extra_tracks: int  # audio and subtitle tracks beyond the first audio track
    high_bit_depth: bool
    signature: tuple[typing.Any, ...]  # clips can be stream-copied together only when these are equal

    @property
    def has_audio(self) -> bool:
        return self.audio_codec is not None


@dataclasses.dataclass(frozen=True)
class JoinPlan:
    width: int
    height: int
    fps: Fraction
    with_audio: bool
    copy: bool


def _fraction(value: str | None) -> Fraction | None:
    try:
        parsed = Fraction(value or "")
    except (ValueError, ZeroDivisionError):
        return None
    return parsed if parsed > 0 else None


def _even(value: float) -> int:
    return max(2, 2 * math.ceil(round(value, 3) / 2))


def probe_join_clip(path: Path | str) -> JoinClip:
    '''Read what joining needs to know about a video. Raises ProbeError if it isn't a usable video.'''
    try:
        out = run_ffmpeg_subprocess([
            "ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
            "-show_data_hash", "md5", str(path),
        ])
    except FFMPEGExecutionError as e:
        raise ProbeError(f"Could not read {path}: {e}") from e
    info = json.loads(out.stdout)
    streams = info.get("streams", [])
    videos = [
        s for s in streams
        if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
    ]
    if not videos:
        raise ProbeError(f"No video stream in {path}")
    video = videos[0]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    audio = audios[0] if audios else {}
    subtitles = [s for s in streams if s.get("codec_type") == "subtitle"]
    fps = _fraction(video.get("avg_frame_rate")) or _fraction(video.get("r_frame_rate"))
    try:
        duration = float(info["format"]["duration"])
    except (KeyError, ValueError) as e:
        raise ProbeError(f"Could not determine the duration of {path}") from e
    if fps is None or duration <= 0 or not video.get("width") or not video.get("height"):
        raise ProbeError(f"Could not determine the size, frame rate or duration of {path}")

    rotation = next((int(d["rotation"]) for d in video.get("side_data_list", []) if "rotation" in d), 0)
    sar = _fraction(str(video.get("sample_aspect_ratio", "")).replace(":", "/")) or Fraction(1)
    width, height = round(video["width"] * sar), int(video["height"])
    if rotation % 180:
        width, height = height, width

    video_keys = (
        "codec_name", "profile", "codec_tag_string", "extradata_hash", "width", "height", "pix_fmt", "time_base",
        "sample_aspect_ratio", "color_range", "color_space", "color_transfer", "color_primaries", "field_order",
    )
    audio_keys = ("codec_name", "profile", "extradata_hash", "sample_rate", "channels", "channel_layout", "time_base")
    pix_fmt = str(video.get("pix_fmt", ""))
    return JoinClip(
        path=Path(path),
        duration=duration,
        width=width,
        height=height,
        fps=fps,
        frames=int(video["nb_frames"]) if str(video.get("nb_frames", "")).isdigit() else None,
        video_codec=str(video.get("codec_name")),
        audio_codec=str(audio.get("codec_name")) if audios else None,
        extra_tracks=max(0, len(audios) - 1) + len(subtitles),
        high_bit_depth="10" in pix_fmt or "12" in pix_fmt,
        signature=(
            rotation, *(video.get(k) for k in video_keys), *(audio.get(k) for k in audio_keys),
        ),
    )


def _output_rate(clips: Sequence[JoinClip]) -> Fraction:
    '''The highest clip frame rate, so no frames are dropped. Variable-rate clips average slightly under their
    nominal rate, so those are rounded up to it.'''
    rate = max(c.fps for c in clips)
    for standard in _STANDARD_RATES:
        if rate <= standard and float(standard - rate) <= 0.02 * float(standard):
            return standard
    return min(rate, Fraction(240)).limit_denominator(1001)


def plan_join(
    clips: Sequence[JoinClip], size: JoinSize = "first", fps: float | None = None, allow_copy: bool = True,
) -> JoinPlan:
    '''Decide the output format; `fps=None` uses the highest rate among the clips.'''
    if not clips:
        raise ValueError("No clips to join.")
    if size == "first":
        width, height = clips[0].width, clips[0].height
    elif size == "largest":
        biggest = max(clips, key=lambda c: c.width * c.height)
        width, height = biggest.width, biggest.height
    else:
        width, height = size
    first = clips[0]
    copy = (
        allow_copy
        and len({c.signature for c in clips}) == 1
        and first.video_codec in _COPY_VIDEO_CODECS
        and first.audio_codec in _COPY_AUDIO_CODECS
        and (width, height) == (first.width, first.height)
        and (fps is None or all(abs(float(c.fps) - fps) < 0.02 for c in clips))
        and not any(ch in str(c.path) for c in clips for ch in "\r\n")  # can't be written in a concat list
    )
    return JoinPlan(
        width=_even(width),
        height=_even(height),
        fps=Fraction(fps).limit_denominator(1001) if fps is not None else _output_rate(clips),
        with_audio=any(c.has_audio for c in clips),
        copy=copy,
    )


def segment_frames(clip: JoinClip, plan: JoinPlan) -> int:
    '''Frames `clip` takes up in the output: its whole length, rounded up to a full frame.

    An excess of under half a frame (at most 25 ms) is only audio encoder padding or timestamp rounding.
    '''
    slack = min(0.5, 0.025 * float(plan.fps))
    return max(1, math.ceil(clip.duration * float(plan.fps) - slack))


def encode_segment(
    clip: JoinClip, output: Path, plan: JoinPlan, *, crf: int = 18, use_cuda: bool = False,
) -> str:
    '''Re-encode all of `clip` to the plan's format, for `join_segments`. Returns any decoding errors ffmpeg reported.

    Audio stays uncompressed here so that encoder padding can't build up into drift across many clips.
    A shorter stream is extended (last frame held, or silence) so each clip's audio starts with its video.
    '''
    frames = segment_frames(clip, plan)
    rate = f"{plan.fps.numerator}/{plan.fps.denominator}"
    w, h = plan.width, plan.height
    inputs: list[FFInput] = [ffinput(clip.path, hwaccel="cuda" if use_cuda else None)]
    maps = ["0:V:0"]
    audio: dict[str, typing.Any] = {}
    if plan.with_audio:
        if not clip.has_audio:
            inputs.append(ffinput(f"anullsrc=r={AUDIO_RATE}:cl=stereo", f="lavfi"))
        maps.append("0:a:0" if clip.has_audio else "1:a:0")
        audio = dict(
            a_f=f"aresample={AUDIO_RATE}:async=1:first_pts=0,aformat=sample_fmts=s16:channel_layouts=stereo,apad",
            c_a="pcm_s16le",
        )
    quality: dict[str, typing.Any] = (
        dict(c_v="h264_nvenc", preset="p5", other_args=[("rc", "vbr"), ("cq", str(crf)), ("b:v", "0")])
        if use_cuda else dict(c_v="libx264", preset="veryfast", crf=crf)
    )
    cmd = FFMPEG(
        inputs=inputs,
        outputs=[ffoutput(
            output,
            y=True,
            maps=maps,
            v_f=(
                f"scale=w='trunc(iw*sar/2)*2':h=ih,setsar=1,"
                f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                f"fps={rate}:start_time=0,tpad=stop=-1:stop_mode=clone,format=yuv420p"
            ),
            vframes=frames,
            t=f"{float(frames / plan.fps):.6f}",
            **audio,
            **quality,
        )],
        loglevel="error",
        other_flags=["nostdin"],
    )
    return (cmd.run().result.stderr or "").strip()


def join_segments(
    paths: Sequence[Path], output: Path, list_file: Path, *, with_audio: bool, copy_audio: bool, hevc: bool = False,
) -> None:
    '''Concatenate same-format files into an MP4 without re-encoding the video.'''
    def quoted(path: Path) -> str:
        return "'" + str(path.absolute()).replace("'", "'\\''") + "'"

    list_file.write_text("".join(f"file {quoted(p)}\n" for p in paths))
    audio: dict[str, typing.Any] = {}
    if with_audio:
        audio = dict(c_a="copy") if copy_audio else dict(c_a="aac", b_a="256k")
    FFMPEG(
        inputs=[ffinput(list_file, f="concat", safe=0)],
        outputs=[ffoutput(
            output,
            y=True,
            maps=["0:V:0", *(["0:a:0"] if with_audio else [])],
            c_v="copy",
            movflags="+faststart",
            other_args=[("tag:v", "hvc1")] if hevc else [],  # browsers on Apple devices need this tag
            **audio,
        )],
        loglevel="error",
        other_flags=["nostdin"],
    ).run()


def verify_join(output: Path, *, duration: float, frames: int | None, width: int, height: int, clips: int) -> None:
    '''Raise JoinMismatchError unless `output` holds all the expected footage at the expected size.'''
    joined = probe_join_clip(output)
    if frames is not None and joined.frames is not None and joined.frames != frames:
        raise JoinMismatchError(f"The joined video has {joined.frames} frames, expected {frames}.")
    # Containers round each clip's length to a frame or an audio packet.
    if abs(joined.duration - duration) > 0.2 + 0.05 * clips:
        raise JoinMismatchError(f"The joined video is {joined.duration:.2f} s long, expected {duration:.2f} s.")
    if (joined.width, joined.height) != (width, height):
        raise JoinMismatchError(f"The joined video is {joined.width}x{joined.height}, expected {width}x{height}.")
