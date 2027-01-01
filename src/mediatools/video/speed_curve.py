'''Playback speed that changes over the length of a video, such as a smooth ramp into slow motion.

A curve is a list of points in source time. Between two points the speed changes smoothly, linearly or not at all until
the next point; before the first and after the last it is constant. Speeds are interpolated on a logarithmic scale, so
that going from 1x to 2x feels like going from 1x to 0.5x.

The output time of a source time is the integral of 1/speed. It is computed on short pieces that each have a constant
speed, and the same pieces drive ffmpeg, so what is planned is exactly what is rendered. `static/editor/speed.js` does
the same calculation for the preview; keep the two in step.
'''
from __future__ import annotations

import dataclasses
import itertools
import math
import typing
from collections.abc import Iterable

MIN_SPEED = 0.02
MAX_SPEED = 50.0
PIECES_PER_RAMP = 24

CurveShape = typing.Literal["smooth", "linear", "hold"]


class CurvePoint(typing.NamedTuple):
    at: float  # source time in seconds
    speed: float
    shape: CurveShape = "smooth"  # how the speed gets to the next point


class Piece(typing.NamedTuple):
    '''A stretch of source with one speed. Times are relative to the start of the clip.'''

    start: float
    end: float
    output: float  # seconds it lasts when played

    @property
    def speed(self) -> float:
        return (self.end - self.start) / self.output


@dataclasses.dataclass(frozen=True)
class SpeedCurve:
    points: tuple[CurvePoint, ...]

    @classmethod
    def of(cls, points: Iterable[CurvePoint]) -> typing.Self:
        ordered = tuple(sorted(points, key=lambda p: p.at))
        if not ordered:
            raise ValueError("A speed curve needs at least one point.")
        return cls(ordered)

    def speed_at(self, at: float) -> float:
        points = self.points
        if at < points[0].at:
            return points[0].speed
        for a, b in itertools.pairwise(points):
            if at < b.at:
                if a.shape == "hold" or a.speed == b.speed:
                    return a.speed
                u = (at - a.at) / (b.at - a.at)
                if a.shape == "smooth":
                    u = u * u * (3 - 2 * u)
                return math.exp(math.log(a.speed) * (1 - u) + math.log(b.speed) * u)
        return points[-1].speed

    def pieces(self, start: float, end: float) -> list[Piece]:
        '''Constant-speed pieces covering the source from `start` to `end`.'''
        edges = [start, *(p.at for p in self.points if start < p.at < end), end]
        result: list[Piece] = []
        for a, b in itertools.pairwise(edges):
            ramp = next((
                (p, q) for p, q in itertools.pairwise(self.points)
                if p.at <= a < q.at and p.shape != "hold" and p.speed != q.speed
            ), None)
            if ramp is None:
                result.append(Piece(a - start, b - start, (b - a) / self.speed_at(a)))
                continue
            before, after = ramp
            n = max(4, math.ceil(PIECES_PER_RAMP * (b - a) / (after.at - before.at)))
            step = (b - a) / n
            for i in range(n):
                s = a + step * i
                # Simpson's rule. The ramp's own end speed is used there, as the next segment may start with a jump.
                right = after.speed if i == n - 1 and b == after.at else self.speed_at(s + step)
                output = step / 6 * (1 / self.speed_at(s) + 4 / self.speed_at(s + step / 2) + 1 / right)
                result.append(Piece(s - start, s + step - start, output))
        return result

    def duration(self, start: float, end: float) -> float:
        '''Seconds that the source from `start` to `end` lasts when played.'''
        return sum(p.output for p in self.pieces(start, end))


def setpts_expression(pieces: Iterable[Piece]) -> str:
    '''An ffmpeg `setpts` expression that moves each frame to its output time.

    A flat sum instead of nested conditions: ffmpeg limits how deeply expressions can be nested.
    '''
    terms = "+".join(f"clip(T-{p.start:.5f},0,{p.end - p.start:.5f})*{1 / p.speed:.6f}" for p in pieces)
    return f"({terms})/TB"
