'''Pictures and waveforms of source files for the editor's timeline, read with ffmpeg when they are asked for.'''
from __future__ import annotations

import asyncio
import collections
import dataclasses
import typing
from collections.abc import Awaitable, Callable, Hashable, Sequence
from pathlib import Path

import numpy as np

from ...contracts.editor import Waveform
from ..errors import InvalidProjectError, MediaFileNotFoundError

_PCM_RATE = 8000
_MAX_PEAKS = 24_000
_PEAKS_PER_SECOND = 50
_TIMEOUT = 120.0  # e.g. for the sound of a long video on a slow disk

T = typing.TypeVar("T")


class _Cache:
    '''Keeps the most recently used results, and computes each one only once at a time.'''

    def __init__(self, size: int) -> None:
        self._size = size
        self._items: collections.OrderedDict[Hashable, asyncio.Future[typing.Any]] = collections.OrderedDict()

    async def get(self, key: Hashable, make: Callable[[], Awaitable[T]]) -> T:
        if (known := self._items.get(key)) is None:
            known = self._items[key] = asyncio.ensure_future(make())
            known.add_done_callback(lambda done: self._drop_failed(key, done))
        self._items.move_to_end(key)
        while len(self._items) > self._size:
            self._items.popitem(last=False)
        # Shielded, since others may be waiting for it when one request is canceled.
        return await asyncio.shield(known)

    def _drop_failed(self, key: Hashable, done: asyncio.Future[typing.Any]) -> None:
        if (done.cancelled() or done.exception() is not None) and self._items.get(key) is done:
            del self._items[key]


@dataclasses.dataclass(frozen=True)
class MediaReader:
    parallel: asyncio.Semaphore = dataclasses.field(default_factory=lambda: asyncio.Semaphore(4))
    _pictures: _Cache = dataclasses.field(default_factory=lambda: _Cache(3000), repr=False)
    _waveforms: _Cache = dataclasses.field(default_factory=lambda: _Cache(60), repr=False)

    async def picture(self, path: Path, at: float, height: int) -> bytes:
        '''A small JPEG of the frame at `at` seconds, or of the last one before it.'''
        async def make() -> bytes:
            for back in (0.0, 0.5, 2.0):
                image = await self.jpeg([
                    "-ss", f"{max(0.0, at - back):.3f}", "-i", str(path), "-map", "0:V:0", "-vf", f"scale=-2:{height}",
                ], quality=5)
                if image or at - back <= 0:
                    break
            if not image:
                raise MediaFileNotFoundError(f"There is no picture at {at:g} s in {path.name}.")
            return image

        return await self._pictures.get((*await _version(path), round(at, 3), height), make)

    async def jpeg(self, args: Sequence[str], quality: int = 3) -> bytes:
        '''The first frame that an ffmpeg command with these inputs and filters produces; empty if there is none.'''
        _, out, _ = await self._run([*args, "-frames:v", "1", "-an", "-c:v", "mjpeg", "-q:v", str(quality), "-f", "image2pipe", "pipe:1"])
        return out

    async def waveform(self, path: Path, duration: float | None = None) -> Waveform:
        async def make() -> Waveform:
            code, pcm, error = await self._run([
                "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", str(_PCM_RATE), "-f", "s16le", "pipe:1",
            ])
            if not pcm:
                # Without sound there is no stream to map; the length of an audio file has to be known, though.
                if duration is None:
                    raise MediaFileNotFoundError(f"There is no sound in {path.name}: {error or f'exit code {code}'}")
                return Waveform(duration=duration, rate=1, peaks=[])
            return await asyncio.to_thread(_peaks, pcm, duration)

        return await self._waveforms.get(await _version(path), make)

    async def _run(self, args: Sequence[str]) -> tuple[int, bytes, str]:
        async with self.parallel:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *args,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, err = await asyncio.wait_for(proc.communicate(), _TIMEOUT)
            except TimeoutError as e:
                raise InvalidProjectError("ffmpeg took too long.") from e
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        return proc.returncode or 0, out, err.decode(errors="replace").strip()


async def _version(path: Path) -> tuple[str, int, int]:
    try:
        stat = await asyncio.to_thread(path.stat)
    except OSError as e:
        raise MediaFileNotFoundError(f"File not found: {path.name}") from e
    return str(path), stat.st_mtime_ns, stat.st_size


def _peaks(pcm: bytes, duration: float | None) -> Waveform:
    samples = np.abs(np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype=np.int16).astype(np.int32))
    seconds = len(samples) / _PCM_RATE
    step = max(_PCM_RATE // _PEAKS_PER_SECOND, -(-len(samples) // _MAX_PEAKS))
    loudest = np.maximum.reduceat(samples, np.arange(0, len(samples), step))
    return Waveform(
        duration=duration or seconds, rate=_PCM_RATE / step, peaks=[int(v) for v in np.rint(loudest / 327.68)],
    )
