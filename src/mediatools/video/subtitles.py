from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

from ..contracts import SubtitleCue, SubtitleTrack
from .ffmpeg.core.command import run_ffmpeg_subprocess
from .ffmpeg.core.probe import probe_dict

WHISPER_TRACK_TITLE = "Mediatools Whisper transcription"
# Stands in for a stream index on transcripts that only exist in the database.
STORED_TRANSCRIPT_INDEX = -1

TEXT_SUBTITLE_CODECS = frozenset(
    {
        "ass",
        "jacosub",
        "microdvd",
        "mov_text",
        "mpl2",
        "realtext",
        "sami",
        "srt",
        "ssa",
        "subrip",
        "subviewer",
        "subviewer1",
        "text",
        "vplayer",
        "webvtt",
    }
)

_TIMESTAMP = re.compile(
    r"(?P<start>(?:\d+:)?\d{2}:\d{2}\.\d+)\s+-->\s+"
    r"(?P<end>(?:\d+:)?\d{2}:\d{2}\.\d+)"
)
_TAG = re.compile(r"<[^>]*>")


def preferred_track(tracks: list[SubtitleTrack]) -> SubtitleTrack | None:
    """The track to use when none was chosen: a Whisper transcript, else the default track, else the first."""
    return (
        next((track for track in tracks if track.title.startswith(WHISPER_TRACK_TITLE)), None)
        or next((track for track in tracks if track.is_default), None)
        or next(iter(tracks), None)
    )


def parse_vtt_timestamp(value: str) -> float:
    clock, _, fraction = value.strip().partition(".")
    parts = [int(part) for part in clock.split(":")]
    seconds = parts.pop()
    minutes = parts.pop() if parts else 0
    hours = parts.pop() if parts else 0
    return hours * 3600 + minutes * 60 + seconds + float(f"0.{fraction or '0'}")


def parse_webvtt(value: str) -> list[SubtitleCue]:
    cues: list[SubtitleCue] = []
    for block in value.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n\n"):
        lines = block.splitlines()
        timing_index = next(
            (index for index, line in enumerate(lines) if _TIMESTAMP.search(line)),
            None,
        )
        if timing_index is None:
            continue
        match = _TIMESTAMP.search(lines[timing_index])
        if match is None:
            continue
        text = _TAG.sub("", "\n".join(lines[timing_index + 1 :])).strip()
        if not text:
            continue
        cues.append(
            SubtitleCue(
                start=parse_vtt_timestamp(match.group("start")),
                end=parse_vtt_timestamp(match.group("end")),
                text=text,
            )
        )
    return cues


def format_vtt_timestamp(value: float) -> str:
    milliseconds = max(0, round(value * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{milliseconds:03d}"


def cues_to_webvtt(cues: list[SubtitleCue]) -> str:
    blocks = [
        f"{format_vtt_timestamp(cue.start)} --> {format_vtt_timestamp(cue.end)}\n{cue.text}"
        for cue in cues
    ]
    return "WEBVTT\n\n" + "\n\n".join(blocks) + ("\n" if blocks else "")


def cues_to_srt(cues: list[SubtitleCue]) -> str:
    return "\n".join(
        f"{number}\n"
        f"{format_vtt_timestamp(cue.start)} --> {format_vtt_timestamp(cue.end)}\n".replace(".", ",")
        + f"{cue.text}\n"
        for number, cue in enumerate(cues, start=1)
    )


def discover_subtitle_tracks(video: Path) -> list[SubtitleTrack]:
    tracks: list[SubtitleTrack] = []
    for stream in cast(list[dict[str, Any]], probe_dict(video)["streams"]):
        if stream.get("codec_type") != "subtitle":
            continue
        codec = str(stream.get("codec_name") or "")
        if codec not in TEXT_SUBTITLE_CODECS:
            continue
        tags = cast(dict[str, Any], stream.get("tags") or {})
        disposition = cast(dict[str, Any], stream.get("disposition") or {})
        title = next(
            (
                str(tags[key]).strip()
                for key in ("title", "handler_name")
                if str(tags.get(key, "")).strip()
            ),
            "",
        )
        language = str(tags.get("language") or "").strip()
        tracks.append(
            SubtitleTrack(
                index=cast(int, stream["index"]),
                title=title or language or f"Subtitle track {len(tracks) + 1}",
                language=language,
                codec=codec,
                is_default=bool(disposition.get("default")),
                is_forced=bool(disposition.get("forced")),
            )
        )
    return tracks


def extract_webvtt(video: Path, stream_index: int) -> str:
    result = run_ffmpeg_subprocess(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(video),
            "-map",
            f"0:{stream_index}",
            "-c:s",
            "webvtt",
            "-f",
            "webvtt",
            "pipe:1",
        ]
    )
    return result.stdout


def extract_subtitle_tracks(video: Path) -> list[SubtitleTrack]:
    tracks = discover_subtitle_tracks(video)
    return [
        track.model_copy(
            update={
                "webvtt": webvtt,
                "cues": parse_webvtt(webvtt),
            }
        )
        for track in tracks
        if (webvtt := extract_webvtt(video, track.index))
    ]
