"""Tests for Whisper transcription contracts and subtitle embedding."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps.api.routers.media import _extract_webvtt, _subtitle_tracks
from mediatools.ai.transcribe import TranscriptionResult, TranscriptionSegment
from mediatools.application.media_jobs.transcribe import (
    WHISPER_TRACK_TITLE,
    embed_subtitles,
    has_whisper_subtitles,
    subtitle_codec_for,
)
from mediatools.contracts import SubtitleCue, SubtitleTrack, TranscribeRequest
from mediatools.index_db import VideoIndexCollection
from mediatools.jobs import PermanentJobError
from mediatools.video.subtitles import (
    cues_to_webvtt,
    extract_subtitle_tracks,
    parse_webvtt,
)

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="ffmpeg not installed"
)


def _result(text: str = "Hello world") -> TranscriptionResult:
    return TranscriptionResult(
        language="en",
        text=text,
        segments=[
            TranscriptionSegment(
                id=0,
                start=0.125,
                end=1.501,
                text=f" {text} ",
                tokens=[1, 2],
                compression_ratio=1.2,
                avg_logprob=-0.1,
                no_speech_prob=0.2,
                seek=0,
                temperature=0.0,
            )
        ],
    )


def _make_video(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=0.5:size=64x48:rate=10",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=1000:duration=0.5",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
    )


def _probe(path: Path) -> dict:
    return json.loads(
        subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_streams",
                str(path),
            ],
            check=True,
            text=True,
            capture_output=True,
        ).stdout
    )


def _subtitle_streams(path: Path) -> list[dict]:
    return [
        stream
        for stream in _probe(path)["streams"]
        if stream["codec_type"] == "subtitle"
    ]


def _subtitle_title(stream: dict) -> str:
    tags = stream["tags"]
    return tags.get("title", tags.get("handler_name", ""))


def _write(path: Path, result: TranscriptionResult) -> None:
    path.write_text(result.to_srt(), encoding="utf-8")


def test_transcription_result_serializes_timed_srt() -> None:
    result = _result("Caption text")
    assert result.to_srt() == ("1\n00:00:00,125 --> 00:00:01,501\nCaption text\n")


def test_parse_webvtt_tracks_all_timed_cues() -> None:
    cues = parse_webvtt(
        "WEBVTT\n\n"
        "intro\n00:00:00.125 --> 00:00:01.500\nHello <b>world</b>\n\n"
        "00:01:00.000 --> 00:01:01.250\nSecond line\n"
    )
    assert [(cue.start, cue.end, cue.text) for cue in cues] == [
        (0.125, 1.5, "Hello world"),
        (60.0, 61.25, "Second line"),
    ]
    assert cues_to_webvtt(cues) == (
        "WEBVTT\n\n"
        "00:00:00.125 --> 00:00:01.500\nHello world\n\n"
        "00:01:00.000 --> 00:01:01.250\nSecond line\n"
    )


def test_video_index_collection_persists_complete_subtitle_document() -> None:
    class Collection:
        name = "video_file_index"

        async def update_one(self, query, update):
            self.query = query
            self.update = update
            return SimpleNamespace(matched_count=1)

    collection = Collection()
    store = VideoIndexCollection.from_collection(collection)  # type: ignore[arg-type]
    track = SubtitleTrack(
        index=2,
        title="English",
        language="en",
        codec="subrip",
        is_default=True,
        is_forced=False,
        cues=[SubtitleCue(start=0.0, end=1.0, text="Stored cue")],
        webvtt="WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nStored cue\n",
    )

    asyncio.run(store.set_subtitle_tracks("hash", [track]))

    assert collection.query == {"file_hash": "hash"}
    assert collection.update["$set"]["subtitles_indexed"] is True
    assert collection.update["$set"]["subtitle_tracks"][0] == track.model_dump(
        mode="json"
    )


def test_transcribe_request_accepts_supported_containers_and_normalizes_language() -> (
    None
):
    request = TranscribeRequest(
        video="/gallery/clip.MOV", model="small", language=" en "
    )
    assert request.language == "en"

    for video in ("clip.mp4", "/gallery/clip"):
        with pytest.raises(ValueError):
            TranscribeRequest(video=video)
    assert TranscribeRequest(video="/gallery/clip.avi").embed is False
    with pytest.raises(ValueError):
        TranscribeRequest(video="/gallery/clip.avi", embed=True)
    with pytest.raises(ValueError):
        TranscribeRequest(video="/gallery/clip.mp4", language=" ")
    with pytest.raises(ValueError):
        TranscribeRequest(video="/gallery/clip.mp4", model="unknown")
    directory = TranscribeRequest(directory="/gallery", recursive=False)
    assert directory.directory == "/gallery"
    assert directory.video is None
    assert directory.recursive is False
    with pytest.raises(ValueError):
        TranscribeRequest()
    with pytest.raises(ValueError):
        TranscribeRequest(video="/gallery/clip.mp4", directory="/gallery")
    with pytest.raises(ValueError):
        TranscribeRequest(directory="gallery")


def test_subtitle_codec_is_container_specific() -> None:
    assert subtitle_codec_for(Path("clip.mp4")) == "mov_text"
    assert subtitle_codec_for(Path("clip.mov")) == "mov_text"
    assert subtitle_codec_for(Path("clip.mkv")) == "subrip"
    with pytest.raises(PermanentJobError, match="Unsupported"):
        subtitle_codec_for(Path("clip.avi"))


@pytest.mark.parametrize(
    ("suffix", "codec"), [(".mp4", "mov_text"), (".mkv", "subrip")]
)
def test_embed_preserves_existing_subtitles_and_replaces_whisper_track(
    tmp_path: Path,
    suffix: str,
    codec: str,
) -> None:
    video = tmp_path / f"clip{suffix}"
    existing_srt = tmp_path / "existing.srt"
    first_srt = tmp_path / "first.srt"
    second_srt = tmp_path / "second.srt"
    temporary_output = tmp_path / f"with-existing{suffix}"
    _make_video(video)
    _write(existing_srt, _result("Keep this"))
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(video),
            "-i",
            str(existing_srt),
            "-map",
            "0",
            "-map",
            "1:0",
            "-c",
            "copy",
            "-c:s",
            codec,
            "-metadata:s:s:0",
            "title=Existing subtitles",
            "-metadata:s:s:0",
            "handler_name=Existing subtitles",
            "-metadata:s:s:0",
            "language=fr",
            str(temporary_output),
        ],
        check=True,
    )
    temporary_output.replace(video)

    _write(first_srt, _result("First transcription"))
    first_output = tmp_path / f"first-output{suffix}"
    embed_subtitles(
        video,
        first_srt,
        first_output,
        model="base",
        language="en",
    )
    assert has_whisper_subtitles(video)
    subtitles = _subtitle_streams(video)
    assert len(subtitles) == 2
    assert [stream["codec_name"] for stream in subtitles] == [codec, codec]
    assert _subtitle_title(subtitles[0]) == "Existing subtitles"
    assert _subtitle_title(subtitles[1]) == f"{WHISPER_TRACK_TITLE} (base)"

    _write(second_srt, _result("Second transcription"))
    second_output = tmp_path / f"second-output{suffix}"
    embed_subtitles(
        video,
        second_srt,
        second_output,
        model="turbo",
        language="en",
    )
    subtitles = _subtitle_streams(video)
    assert len(subtitles) == 2
    assert _subtitle_title(subtitles[0]) == "Existing subtitles"
    assert _subtitle_title(subtitles[1]) == f"{WHISPER_TRACK_TITLE} (turbo)"
    extracted = tmp_path / "extracted.srt"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(video),
            "-map",
            "0:s:1",
            str(extracted),
        ],
        check=True,
    )
    assert "Second transcription" in extracted.read_text(encoding="utf-8")
    webvtt = asyncio.run(_extract_webvtt(video, subtitles[1]["index"]))
    assert webvtt.startswith("WEBVTT")
    assert "Second transcription" in webvtt
    tracks = _subtitle_tracks(video)
    assert [track.title for track in tracks] == [
        "Existing subtitles",
        f"{WHISPER_TRACK_TITLE} (turbo)",
    ]
    assert all(track.codec == codec for track in tracks)
    indexed_tracks = extract_subtitle_tracks(video)
    assert [track.cues[0].text for track in indexed_tracks] == [
        "Keep this",
        "Second transcription",
    ]
    assert all(track.webvtt and track.webvtt.startswith("WEBVTT") for track in indexed_tracks)
    assert not first_output.exists()
    assert not second_output.exists()
