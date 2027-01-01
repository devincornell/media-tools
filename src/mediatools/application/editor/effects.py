'''The built-in effects of the video editor, written as ffmpeg filters.

`static/editor/look.js` imitates most of them in the browser during playback, and asks the server for a still when the
video is paused where it can't.
'''
from __future__ import annotations

import dataclasses
import typing
from collections.abc import Callable, Mapping

from ...contracts.editor import EffectInfo, EffectOption, EffectParam
from ..errors import InvalidProjectError

Value = float | str
Filter = tuple[str, dict[str, str]]


class Size(typing.NamedTuple):
    width: int
    height: int


@dataclasses.dataclass(frozen=True)
class Effect:
    info: EffectInfo
    # The filters for the parameter values and the size of the picture they are applied to.
    build: Callable[[Mapping[str, typing.Any], Size], list[Filter]]
    # Whether it is applied to the finished frame, bars included, instead of to the video before it is fitted.
    on_frame: bool = False

    def filters(self, given: Mapping[str, Value], size: Size) -> list[Filter]:
        return self.build(self._values(given), size)

    def _values(self, given: Mapping[str, Value]) -> dict[str, Value]:
        params = {p.name: p for p in self.info.params}
        if unknown := given.keys() - params.keys():
            raise InvalidProjectError(f"{self.info.label} has no setting {min(unknown)!r}.")
        return {name: _checked(self.info.label, p, given.get(name, p.default)) for name, p in params.items()}


def _checked(effect: str, param: EffectParam, value: Value) -> Value:
    where = f"{effect}: {param.label}"
    if param.type == "number":
        low, high = param.min or 0.0, param.max or 0.0
        if isinstance(value, str) or not low <= value <= high:
            raise InvalidProjectError(f"{where} must be a number from {low:g} to {high:g}.")
        return value
    if not isinstance(value, str):
        raise InvalidProjectError(f"{where} must be text.")
    if param.type == "choice" and value not in {o.value for o in param.options}:
        raise InvalidProjectError(f"{where} can't be {value!r}.")
    # Clips are compiled as ffstudio graphs, which use braces for parameters.
    if param.type == "text" and (not value.isprintable() or "{" in value or "}" in value):
        raise InvalidProjectError(f"{where} can't contain line breaks or braces.")
    return value


def _slider(name: str, label: str, default: float, low: float, high: float, unit: str = "") -> EffectParam:
    return EffectParam(name=name, label=label, type="number", default=default, min=low, max=high, step=1, unit=unit)


def _choice(name: str, label: str, default: str, *options: tuple[str, str]) -> EffectParam:
    return EffectParam(
        name=name, label=label, type="choice", default=default,
        options=[EffectOption(value=value, label=text) for value, text in options],
    )


def _color(p: Mapping[str, typing.Any], size: Size) -> list[Filter]:
    filters: list[Filter] = [("eq", {
        "brightness": f"{p['brightness'] / 200:.4f}",
        "contrast": f"{1 + p['contrast'] / 100:.4f}",
        "saturation": f"{1 + p['saturation'] / 100:.4f}",
    })]
    if p["warmth"]:
        filters.append(("colortemperature", {"temperature": f"{6500 - 30 * p['warmth']:.0f}"}))
    return filters


def _zoom(p: Mapping[str, typing.Any], size: Size) -> list[Filter]:
    zoom = p["zoom"] / 100
    return [("crop", {
        "w": f"iw/{zoom:.4f}", "h": f"ih/{zoom:.4f}",
        "x": f"(iw-ow)*{(p['x'] + 100) / 200:.4f}", "y": f"(ih-oh)*{(p['y'] + 100) / 200:.4f}",
    })]


def _turn(p: Mapping[str, typing.Any], size: Size) -> list[Filter]:
    rotate: dict[str, list[Filter]] = {
        "0": [], "90": [("transpose", {"dir": "clock"})], "180": [("hflip", {}), ("vflip", {})],
        "270": [("transpose", {"dir": "cclock"})],
    }
    mirror: dict[str, list[Filter]] = {"none": [], "horizontal": [("hflip", {})], "vertical": [("vflip", {})]}
    return [*rotate[p["rotate"]], *mirror[p["mirror"]]]


def _text(p: Mapping[str, typing.Any], size: Size) -> list[Filter]:
    if not p["text"].strip():
        return []
    margin = round(size.height * 0.06)
    y = {"top": f"{margin}", "middle": "(h-text_h)/2", "bottom": f"h-text_h-{margin}"}[p["position"]]
    options = {
        "text": p["text"], "expansion": "none", "font": "Sans", "fontcolor": "white",
        "fontsize": f"{max(6, round(size.height * p['size'] / 100))}", "x": "(w-text_w)/2", "y": y,
    }
    if p["background"] == "box":
        options |= {"box": "1", "boxcolor": "black@0.55", "boxborderw": f"{max(2, round(size.height * 0.015))}"}
    else:
        options |= {"borderw": f"{max(1, round(size.height * 0.003))}", "bordercolor": "black@0.7"}
    return [("drawtext", options)]


EFFECTS: dict[str, Effect] = {e.info.kind: e for e in (
    Effect(EffectInfo(
        kind="color", label="Color", icon="fa-sliders", hint="Brightness, contrast, saturation and warmth",
        params=[
            _slider("brightness", "Brightness", 0, -100, 100),
            _slider("contrast", "Contrast", 0, -100, 100),
            _slider("saturation", "Saturation", 0, -100, 100),
            _slider("warmth", "Warmth", 0, -100, 100),
        ],
    ), _color),
    Effect(EffectInfo(
        kind="bw", label="Black & white", icon="fa-circle-half-stroke", hint="Remove all color",
    ), lambda p, size: [("hue", {"s": "0"})]),
    Effect(EffectInfo(
        kind="zoom", label="Zoom & crop", icon="fa-magnifying-glass-plus", hint="Fill the frame with a part of the picture",
        params=[
            _slider("zoom", "Zoom", 125, 100, 400, unit="%"),
            _slider("x", "Left / right", 0, -100, 100),
            _slider("y", "Up / down", 0, -100, 100),
        ],
    ), _zoom),
    Effect(EffectInfo(
        kind="turn", label="Rotate & mirror", icon="fa-rotate-right", hint="Turn the picture or flip it",
        params=[
            _choice("rotate", "Rotate", "90", ("0", "No rotation"), ("90", "90° right"), ("180", "180°"), ("270", "90° left")),
            _choice("mirror", "Mirror", "none", ("none", "No mirroring"), ("horizontal", "Left \u2194 right"), ("vertical", "Top \u2194 bottom")),
        ],
    ), _turn),
    Effect(EffectInfo(
        kind="text", label="Text", icon="fa-font", hint="A line of text over the picture",
        params=[
            EffectParam(name="text", label="Text", type="text", default=""),
            _choice("position", "Position", "bottom", ("top", "Top"), ("middle", "Middle"), ("bottom", "Bottom")),
            _slider("size", "Size", 7, 2, 30, unit="%"),
            _choice("background", "Style", "outline", ("outline", "Outline"), ("box", "On a dark box")),
        ],
    ), _text, on_frame=True),
    Effect(EffectInfo(
        kind="blur", label="Blur", icon="fa-droplet", hint="Soften the whole picture",
        params=[_slider("amount", "Amount", 20, 1, 100)],
    ), lambda p, size: [("gblur", {"sigma": f"{size.height * p['amount'] / 2500:.3f}"})]),
    Effect(EffectInfo(
        kind="vignette", label="Vignette", icon="fa-circle-dot", hint="Darken the edges",
        params=[_slider("amount", "Amount", 40, 1, 100)],
    ), lambda p, size: [("vignette", {"angle": f"{1.2 * p['amount'] / 100:.4f}"})]),
    Effect(EffectInfo(
        kind="sharpen", label="Sharpen", icon="fa-wand-magic-sparkles", hint="Bring out details",
        params=[_slider("amount", "Amount", 40, 1, 100)],
    ), lambda p, size: [("unsharp", {"luma_msize_x": "5", "luma_msize_y": "5", "luma_amount": f"{p['amount'] / 50:.3f}"})]),
    Effect(EffectInfo(
        kind="denoise", label="Reduce noise", icon="fa-broom", hint="Clean up grainy footage",
        params=[_slider("amount", "Amount", 40, 1, 100)],
    ), lambda p, size: [("hqdn3d", {"luma_spatial": f"{p['amount'] / 10:.2f}"})]),
    Effect(EffectInfo(
        kind="stabilize", label="Stabilize", icon="fa-hand", hint="Reduce small shakes",
    ), lambda p, size: [("deshake", {"rx": "32", "ry": "32"})]),
)}


def effect(kind: str) -> Effect:
    found = EFFECTS.get(kind)
    if found is None:
        raise InvalidProjectError(f"There is no effect {kind!r}.")
    return found
