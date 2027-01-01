'''Turns a clip of a project into an ffstudio graph: speed, effects, fitting to the frame, fades.

Going through the ffstudio compiler means that saved graphs can be used as effects, and that every option is escaped
and checked against the local ffmpeg build.
'''
from __future__ import annotations

import typing
from collections.abc import Collection, Mapping
from fractions import Fraction

from ...contracts.editor import ClipEffect, GraphEffect, ProjectClip, ProjectFrame
from ...contracts.studio import GraphSummary
from ...video.ffmpeg.filtergraph import (
    CompiledGraph,
    Edge,
    FilterCatalog,
    FilterGraphDoc,
    FilterNode,
    GraphNode,
    GraphRef,
    InputNode,
    NodePads,
    OutputNode,
    OutputPadDef,
    compile_graph,
    graph_interface,
)
from ...video.speed_curve import setpts_expression
from ..errors import InvalidProjectError
from .effects import Filter, Size, effect

AUDIO_RATE = 48000
# Long enough to avoid a click where two clips meet, too short to hear.
_CUT_FADE = 0.006
_TIMING_FILTERS = frozenset({
    "setpts", "asetpts", "atempo", "rubberband", "trim", "atrim", "reverse", "areverse", "loop", "aloop", "concat",
    "tile", "thumbnail", "select", "aselect", "zoompan", "palettegen",
})
_SILENCE = {"r": str(AUDIO_RATE), "cl": "stereo"}

Tap = tuple[str, str]  # a node and its output pad


def frame_rate(frame: ProjectFrame) -> Fraction:
    '''The exact rate, such as 30000/1001 for 29.97.'''
    return Fraction(frame.fps).limit_denominator(1001)


class GraphPads(typing.NamedTuple):
    '''The pads of a saved graph that a clip is run through.'''

    video_in: str | None
    audio_in: str | None
    video_out: str | None
    audio_out: str | None


def clip_pads(interface: NodePads) -> GraphPads | None:
    '''How a clip can go through a graph with these pads, or None if it can't.'''
    keys: list[str | None] = []
    for pads in (interface.inputs, interface.outputs):
        if len({p.key.partition(":")[0] for p in pads}) != 1:
            return None  # needs or writes several files
        for kind in ("video", "audio"):
            found = [p.key for p in pads if p.type == kind]
            if len(found) > 1:
                return None
            keys.append(found[0] if found else None)
    result = GraphPads(*keys)
    # A graph that makes a picture from the sound, or the reverse, isn't an effect.
    if result.video_out and not result.video_in or result.audio_out and not result.audio_in:
        return None
    return result


def graph_effect(graph: GraphSummary) -> GraphEffect | None:
    '''A saved graph as an effect, if it can be one.'''
    if clip_pads(graph.interface) is None:
        return None
    timing = [f for f in graph.filters if f in _TIMING_FILTERS]
    return GraphEffect(
        graph_id=graph.id, name=graph.name, description=graph.description, params=graph.params,
        warning=(
            f"Changes the timing ({', '.join(timing)}), but a clip keeps its length: use the speed line for that."
            if timing else None
        ),
    )


class _Builder:
    def __init__(self) -> None:
        self.nodes: list[InputNode | FilterNode | GraphNode | OutputNode] = []
        self.edges: list[Edge] = []

    def link(self, source: Tap, node: str, pad: str) -> None:
        self.edges.append(Edge(source=source[0], source_pad=source[1], target=node, target_pad=pad))

    def input(self, node_id: str) -> None:
        self.nodes.append(InputNode(id=node_id, name=node_id))

    def filter(self, name: str, options: Mapping[str, str], *sources: Tap) -> Tap:
        node_id = f"n{len(self.nodes)}"
        # Not validated, since the expression of an elaborate speed curve is longer than an option of a graph may be.
        self.nodes.append(FilterNode.model_construct(id=node_id, filter=name, options=dict(options), args=[], params={}))
        for i, source in enumerate(sources):
            self.link(source, node_id, str(i))
        return node_id, "0"

    def chain(self, source: Tap, filters: Collection[Filter]) -> Tap:
        for name, options in filters:
            source = self.filter(name, options, source)
        return source

    def output(self, video: Tap, audio: Tap | None = None) -> None:
        pads = [OutputPadDef(name="v", type="video")]
        self.link(video, "out", "v")
        if audio is not None:
            pads.append(OutputPadDef(name="a", type="audio"))
            self.link(audio, "out", "a")
        self.nodes.append(OutputNode(id="out", pads=pads))

    def compile(self, catalog: FilterCatalog, refs: Mapping[str, GraphRef]) -> CompiledGraph:
        doc = FilterGraphDoc.model_construct(version=1, nodes=self.nodes, edges=self.edges, params=[])
        compiled = compile_graph(doc, catalog, refs)
        if not compiled.ok:
            raise InvalidProjectError("; ".join(i.message for i in compiled.errors[:3]))
        return compiled


def _fit(b: _Builder, source: Tap, fit: str, width: int, height: int) -> Tap:
    source = b.chain(source, [("scale", {"w": "trunc(iw*sar/2)*2", "h": "trunc(ih/2)*2"}), ("setsar", {"sar": "1"})])

    def scaled(mode: str, w: int, h: int) -> Tap:
        return b.filter("scale", {
            "w": str(w), "h": str(h), "force_original_aspect_ratio": mode, "force_divisible_by": "2", "flags": "lanczos",
        }, source)

    if fit == "cover":
        fitted = b.filter("crop", {"w": str(width), "h": str(height)}, scaled("increase", width, height))
    elif fit == "blur":
        # Blurred at a small size, which looks the same and is far quicker.
        w, h = max(32, width // 16 * 2), max(32, height // 16 * 2)
        back = b.chain(scaled("increase", w, h), [
            ("crop", {"w": str(w), "h": str(h)}), ("gblur", {"sigma": f"{h / 24:.2f}"}), ("eq", {"brightness": "-0.08"}),
            ("scale", {"w": str(width), "h": str(height)}), ("setsar", {"sar": "1"}),
        ])
        fitted = b.filter("overlay", {"x": "(W-w)/2", "y": "(H-h)/2"}, back, scaled("decrease", width, height))
    else:
        fitted = b.filter("pad", {
            "w": str(width), "h": str(height), "x": "(ow-iw)/2", "y": "(oh-ih)/2",
        }, scaled("decrease", width, height))
    return b.filter("setsar", {"sar": "1"}, fitted)


def _through_graph(
    b: _Builder, item: ClipEffect, refs: Mapping[str, GraphRef], video: Tap, audio: Tap | None, seconds: float,
) -> tuple[Tap, Tap | None]:
    ref = refs.get(item.graph_id or "")
    if ref is None or item.graph_id is None:
        raise InvalidProjectError("An ffstudio graph used as an effect no longer exists. Remove the effect.")
    pads = clip_pads(graph_interface(ref.doc))
    if pads is None:
        raise InvalidProjectError(f"The ffstudio graph {ref.name!r} can't be an effect: it needs one input and one output.")
    node_id = f"n{len(b.nodes)}"
    known = {p.name for p in ref.doc.params}
    # Values for parameters that were removed from the graph since then don't matter.
    options = {k: v if isinstance(v, str) else f"{v:g}" for k, v in item.params.items() if k in known}
    b.nodes.append(GraphNode(id=node_id, graph_id=item.graph_id, options=options))
    if pads.video_in is not None:
        b.link(video, node_id, pads.video_in)
    if pads.audio_in is not None:
        # Limited, since ffmpeg would never finish if nothing uses the graph's sound.
        b.link(audio or b.filter("anullsrc", {**_SILENCE, "duration": f"{seconds:.4f}"}), node_id, pads.audio_in)
    return (
        (node_id, pads.video_out) if pads.video_out is not None else video,
        (node_id, pads.audio_out) if pads.audio_out is not None and audio is not None else audio,
    )


def _look(
    b: _Builder, clip: ProjectClip, frame: ProjectFrame, source: Size, refs: Mapping[str, GraphRef],
    video: Tap, audio: Tap | None, seconds: float,
) -> tuple[Tap, Tap | None]:
    '''The effects, and fitting the picture to the frame.'''
    active = [e for e in clip.effects if e.enabled]
    for item in active:
        if item.kind == "graph":
            video, audio = _through_graph(b, item, refs, video, audio, seconds)
        elif not (found := effect(item.kind)).on_frame:
            video = b.chain(video, found.filters(item.params, source))
    video = _fit(b, video, clip.fit or frame.fit, frame.width, frame.height)
    for item in active:
        if item.kind != "graph" and (found := effect(item.kind)).on_frame:
            video = b.chain(video, found.filters(item.params, Size(frame.width, frame.height)))
    return video, audio


def clip_graph(
    clip: ProjectClip, frame: ProjectFrame, frames: int, source: Size, catalog: FilterCatalog,
    refs: Mapping[str, GraphRef], *, sound: typing.Literal["file", "silence"] | None,
) -> CompiledGraph:
    '''The graph for a segment of `frames` frames. It never ends by itself, so the command has to limit its output.

    The first input is the source video from `clip.start` to `clip.end`. With `sound="file"`, the second one is the clip's
    sound, already at the right speed.
    '''
    rate = frame_rate(frame)
    fps = f"{rate.numerator}/{rate.denominator}"
    seconds = float(frames / rate)
    pieces = clip.curve.pieces(clip.start, clip.end)
    b = _Builder()
    b.input("clip")
    timed: list[Filter] = [("settb", {"expr": "AVTB"}), ("setpts", {"expr": setpts_expression(pieces)})]
    if clip.slow_motion != "repeat" and any(p.speed < 0.99 for p in pieces):
        mode = {"mi_mode": "blend"} if clip.slow_motion == "blend" else {"mi_mode": "mci", "mc_mode": "aobmc", "vsbmc": "1"}
        timed.append(("minterpolate", {"fps": fps, **mode}))
    timed.append(("fps", {"fps": fps, "start_time": "0"}))
    video = b.chain(("clip", "v"), timed)
    audio: Tap | None = None
    if sound == "file":
        b.input("sound")
        audio = ("sound", "a")
    video, audio = _look(b, clip, frame, source, refs, video, audio, seconds)

    fade_in, fade_out = min(clip.fade_in, seconds), min(clip.fade_out, seconds)
    finish: list[Filter] = [
        ("fps", {"fps": fps, "start_time": "0"}), ("tpad", {"stop": "-1", "stop_mode": "clone"}),
    ]
    if fade_in:
        finish.append(("fade", {"type": "in", "start_time": "0", "duration": f"{fade_in:.4f}"}))
    if fade_out:
        finish.append(("fade", {"type": "out", "start_time": f"{seconds - fade_out:.4f}", "duration": f"{fade_out:.4f}"}))
    finish.append(("format", {"pix_fmts": "yuv420p"}))
    video = b.chain(video, finish)

    if sound == "silence":
        audio = b.filter("anullsrc", _SILENCE)
    elif audio is not None:
        cut_in, cut_out = max(_CUT_FADE, fade_in), max(_CUT_FADE, fade_out)
        audio = b.chain(audio, [
            ("aresample", {"sample_rate": str(AUDIO_RATE)}),
            ("aformat", {"sample_fmts": "fltp", "channel_layouts": "stereo"}),
            ("volume", {"volume": f"{clip.volume:.4f}"}),
            ("afade", {"type": "in", "start_time": "0", "duration": f"{cut_in:.4f}"}),
            ("afade", {"type": "out", "start_time": f"{max(0.0, seconds - cut_out):.4f}", "duration": f"{cut_out:.4f}"}),
            ("apad", {}),
        ])
    b.output(video, audio)
    return b.compile(catalog, refs)


def still_graph(
    clip: ProjectClip, frame: ProjectFrame, height: int, source: Size, catalog: FilterCatalog,
    refs: Mapping[str, GraphRef],
) -> CompiledGraph:
    '''The graph for a single picture of a clip.'''
    b = _Builder()
    b.input("clip")
    video, _ = _look(b, clip, frame, source, refs, ("clip", "v"), None, 0.1)
    if height < frame.height:
        video = b.filter("scale", {"w": "-2", "h": str(height // 2 * 2)}, video)
    b.output(video)
    return b.compile(catalog, refs)
