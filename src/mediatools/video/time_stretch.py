'''Plays sound at a changing speed without changing its pitch.

ffmpeg's `atempo` can do this too, but it finds its position by counting what it has played, which drifts by seconds in
quiet passages. Here every short block is taken from where the speed curve says it should be, give or take 8 ms, so
sound can't move away from the picture (this is known as WSOLA).
'''
from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from .speed_curve import Piece

CHANNELS = 2
_BLOCK = 2048  # samples; blocks overlap by half
_HOP = _BLOCK // 2
_REACH = 384  # how far a block may be moved to line up with the one before
_COARSE = 4


def follow_speed(source: Path, output: Path, pieces: Sequence[Piece], samples: int, rate: int) -> None:
    '''Write `samples` samples of the sound in `source`, played at the speeds of `pieces`, to `output`.

    Both files hold interleaved 16-bit stereo without a header. The source is read as it is needed, since it can be large.
    '''
    size = source.stat().st_size // (2 * CHANNELS)
    sound = np.memmap(source, np.int16, "r", shape=(size, CHANNELS)) if size else np.zeros((0, CHANNELS), np.int16)
    blocks = math.ceil(samples / _HOP) + 1
    output_edges = np.cumsum([0.0, *(p.output for p in pieces)])
    source_edges = [pieces[0].start, *(p.end for p in pieces)]
    # Block n is centered on output sample n * _HOP, and starts half a block before that.
    starts = np.rint(np.interp(np.arange(blocks) * _HOP / rate, output_edges, source_edges) * rate).astype(int) - _HOP

    window = np.hanning(_BLOCK + 1)[:-1, None].astype(np.float32)
    tail = np.zeros((_HOP, CHANNELS), np.float32)
    left, previous = samples, None
    with output.open("wb") as file:
        for wanted in starts.tolist():
            start = wanted if previous is None else wanted + _shift(sound, previous + _HOP, wanted)
            block = _read(sound, start, _BLOCK) * window
            if previous is not None:
                mixed = np.clip(np.rint(tail + block[:_HOP]), -32768, 32767).astype(np.int16)
                file.write(mixed[:left].tobytes())
                left -= min(left, _HOP)
            tail, previous = block[_HOP:], start


def _read(sound: np.ndarray, start: int, length: int) -> np.ndarray:
    '''A part of the sound, with silence before its start and after its end.'''
    result = np.zeros((length, CHANNELS), np.float32)
    low, high = max(0, start), min(len(sound), start + length)
    if low < high:
        result[low - start:high - start] = sound[low:high]
    return result


def _shift(sound: np.ndarray, following: int, wanted: int) -> int:
    '''How far to move the block at `wanted` so that it continues the previous one like the block at `following` would.'''
    if following == wanted:
        return 0
    template = _read(sound, following, _BLOCK).sum(axis=1)
    area = _read(sound, wanted - _REACH, _BLOCK + 2 * _REACH).sum(axis=1)
    if np.abs(template).max() < 8:
        return 0  # as good as silent
    coarse = _COARSE * _best(area.reshape(-1, _COARSE).mean(axis=1), template.reshape(-1, _COARSE).mean(axis=1))
    low = max(0, coarse - _COARSE)
    return low + _best(area[low:min(len(area), coarse + _COARSE + _BLOCK)], template) - _REACH


def _best(area: np.ndarray, template: np.ndarray) -> int:
    '''The offset in `area` where it is most similar to `template`, whatever the loudness.'''
    match = np.correlate(area, template, "valid")
    energy = np.cumsum(np.concatenate(([0.0], area.astype(np.float64) ** 2)))
    loudness = np.sqrt(energy[len(template):] - energy[:-len(template)])
    return int(np.argmax(match / (loudness + 1.0)))
