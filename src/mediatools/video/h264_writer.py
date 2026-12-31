"""Write OpenCV (BGR uint8) frames to a widely playable H.264 MP4 through ffmpeg.

OpenCV's pip build can only write MPEG-4 Part 2 ("mp4v"), which browsers, QuickTime and
most built-in players reject. This pipes raw frames into ffmpeg, producing yuv420p H.264
with the index at the front of the file (faststart). On macOS it uses the VideoToolbox
hardware encoder when ffmpeg provides it; otherwise it uses libx264. When an
`audio_source` is provided, its audio streams are copied into the result.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Literal

import numpy as np

# Most hardware H.264 decoders cannot play frames wider than about 4096 pixels.
DEFAULT_MAX_WIDTH = 3840
H264Encoder = Literal["auto", "libx264", "h264_videotoolbox"]


@lru_cache(maxsize=8)
def _ffmpeg_has_encoder(ffmpeg: str, encoder: str) -> bool:
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
        check=True,
    )
    names = {
        columns[1]
        for line in result.stdout.splitlines()
        if len(columns := line.split()) >= 2
    }
    return encoder in names


def _select_encoder(ffmpeg: str, encoder: H264Encoder) -> str:
    if encoder == "auto":
        if sys.platform == "darwin" and _ffmpeg_has_encoder(
            ffmpeg, "h264_videotoolbox"
        ):
            return "h264_videotoolbox"
        return "libx264"
    if not _ffmpeg_has_encoder(ffmpeg, encoder):
        raise RuntimeError(f"ffmpeg does not provide the {encoder!r} H.264 encoder")
    return encoder


def _videotoolbox_quality(crf: int) -> int:
    """Map x264's CRF range onto VideoToolbox's quality scale."""
    if not 0 <= crf <= 51:
        raise ValueError(f"crf must be between 0 and 51, got {crf}")
    return max(1, round((51 - crf) * 100 / 51))


class H264Writer:
    """Encode frames with `writer.write(frame)`; call `close()` (e.g. in `finally`) to finish.

    Frames must all be `size` (width, height). Output wider than `max_width` is scaled
    down with its aspect ratio kept, and dimensions are rounded to even numbers as
    yuv420p requires. Closing after an error still leaves a playable partial file.
    """

    def __init__(
        self,
        output: Path,
        fps: float,
        size: tuple[int, int],
        crf: int = 20,
        preset: str = "fast",
        max_width: int = DEFAULT_MAX_WIDTH,
        audio_source: Path | None = None,
        encoder: H264Encoder = "auto",
    ) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            raise RuntimeError(
                "ffmpeg not found on PATH; it is needed to encode H.264 output"
            )
        if not 0 <= crf <= 51:
            raise ValueError(f"crf must be between 0 and 51, got {crf}")
        self._output = output
        self._shape = (size[1], size[0], 3)
        self._encoder = _select_encoder(ffmpeg, encoder)
        # Quotes protect the comma inside min() from the filtergraph parser.
        scale = f"scale='min({max_width // 2 * 2},trunc(iw/2)*2)':-2"
        command = [
            ffmpeg, "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{size[0]}x{size[1]}", "-framerate", f"{fps:.6f}",
            "-i", "-",
        ]  # fmt: skip
        if audio_source is not None:
            command.extend(["-i", str(audio_source)])
        command.extend(["-map", "0:v:0"])
        if audio_source is not None:
            command.extend(["-map", "1:a?"])
        command.extend(
            [
                "-vf",
                scale,
                "-c:v",
                self._encoder,
            ]
        )
        if self._encoder == "h264_videotoolbox":
            command.extend(["-allow_sw", "0", "-q:v", str(_videotoolbox_quality(crf))])
        else:
            command.extend(["-preset", preset, "-crf", str(crf)])
        command.extend(["-pix_fmt", "yuv420p"])
        if audio_source is not None:
            command.extend(["-c:a", "copy", "-shortest"])
        command.extend(["-movflags", "+faststart", str(output)])
        self._process: subprocess.Popen[bytes] = subprocess.Popen(
            command, stdin=subprocess.PIPE, start_new_session=os.name == "posix"
        )
        from ..jobs.resources import register_process

        register_process(self._process)

    def write(self, frame: np.ndarray) -> None:
        if frame.shape != self._shape or frame.dtype != np.uint8:
            raise ValueError(
                f"expected a {self._shape} uint8 frame, got {frame.shape} {frame.dtype}"
            )
        assert self._process.stdin is not None
        try:
            self._process.stdin.write(np.ascontiguousarray(frame).tobytes())
        except BrokenPipeError as e:
            raise RuntimeError(
                f"ffmpeg exited early while writing {self._output}"
            ) from e

    def close(self) -> None:
        from ..jobs.resources import unregister_process

        if self._process.stdin is not None and not self._process.stdin.closed:
            try:
                self._process.stdin.close()
            except BrokenPipeError:
                pass
        try:
            code = self._process.wait()
        finally:
            unregister_process(self._process)
        if code != 0:
            raise RuntimeError(
                f"ffmpeg failed with exit code {code} while writing {self._output}"
            )
