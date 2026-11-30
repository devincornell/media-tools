import dataclasses
import pathlib
import typing
from collections.abc import Mapping


@dataclasses.dataclass(frozen=True, slots=True)
class TranscriptionSegment:
    id: int
    start: float
    end: float
    text: str
    tokens: list[int]
    compression_ratio: float
    avg_logprob: float
    no_speech_prob: float
    seek: int
    temperature: float

    @classmethod
    def from_dict(cls, data: Mapping[str, typing.Any]) -> typing.Self:
        return cls(
            id=typing.cast(int, data["id"]),
            start=typing.cast(float, data["start"]),
            end=typing.cast(float, data["end"]),
            text=typing.cast(str, data["text"]),
            tokens=typing.cast(list[int], data["tokens"]),
            compression_ratio=typing.cast(float, data["compression_ratio"]),
            avg_logprob=typing.cast(float, data["avg_logprob"]),
            no_speech_prob=typing.cast(float, data["no_speech_prob"]),
            seek=typing.cast(int, data["seek"]),
            temperature=typing.cast(float, data["temperature"]),
        )


@dataclasses.dataclass(frozen=True, slots=True)
class TranscriptionResult:
    language: str
    text: str
    segments: list[TranscriptionSegment]

    @classmethod
    def from_dict(cls, data: Mapping[str, typing.Any]) -> typing.Self:
        return cls(
            language=typing.cast(str, data["language"]),
            text=typing.cast(str, data["text"]),
            segments=[
                TranscriptionSegment.from_dict(segment)
                for segment in typing.cast(
                    list[Mapping[str, typing.Any]], data["segments"]
                )
            ],
        )

    def to_srt(self) -> str:
        """Serialize the timed segments as SubRip subtitles."""
        entries = []
        for number, segment in enumerate(
            (segment for segment in self.segments if segment.text.strip()), start=1
        ):
            entries.append(
                f"{number}\n"
                f"{_srt_timestamp(segment.start)} --> {_srt_timestamp(segment.end)}\n"
                f"{segment.text.strip()}\n"
            )
        return "\n".join(entries)


def _srt_timestamp(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    whole_seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d},{milliseconds:03d}"


def transcribe_video_openai(
    video_path: pathlib.Path | str,
    *,
    model_name: str = "base",
    language: str | None = None,
) -> TranscriptionResult:
    """Transcribe a media file with OpenAI's local Whisper model."""
    model = load_openai_whisper_model(model_name)
    return transcribe_video_with_model(
        model,
        video_path,
        language=language,
    )


def load_openai_whisper_model(model_name: str) -> typing.Any:
    """Load one Whisper model for reuse across multiple videos."""
    try:
        import whisper
    except ImportError as e:
        raise ImportError(
            "The 'openai-whisper' library is missing. "
            "To enable transcription, reinstall this package with the transcribe extra: "
            "pip install 'mediatools[transcribe]'"
        ) from e

    return whisper.load_model(model_name)


def transcribe_video_with_model(
    model: typing.Any,
    video_path: pathlib.Path | str,
    *,
    language: str | None = None,
) -> TranscriptionResult:
    """Transcribe a media file with an already-loaded Whisper model."""
    options: dict[str, typing.Any] = {}
    if language is not None:
        options["language"] = language
    result: Mapping[str, typing.Any] = model.transcribe(str(video_path), **options)
    return TranscriptionResult.from_dict(result)
