'''Renders a video project: every clip becomes a segment of the same format, which are joined and mixed with the music.'''
from __future__ import annotations

import asyncio
import os
import shutil
import typing
from collections.abc import Awaitable, Callable, Sequence
from fractions import Fraction
from pathlib import Path

import pydantic

from ...contracts.editor import ProjectClip, ProjectDoc, ProjectFrame, ProjectMusic
from ...jobs import JobContext, PermanentJobError
from ...video.ffmpeg import (
    FFMPEG,
    FFMPEGError,
    JoinClip,
    JoinMismatchError,
    ffinput,
    ffoutput,
    probe_join_clip,
    verify_join,
)
from ...video.ffmpeg.filtergraph import FilterCatalog, FilterGraphDoc, GraphRef
from ...video.time_stretch import CHANNELS, follow_speed
from ..errors import InvalidProjectError
from ..media_jobs.ffmpeg_run import failure_reason, run_ffmpeg
from ..media_jobs.handlers import MediaJobDeps, Result, _Base, _capped
from .clip_graph import AUDIO_RATE, clip_graph, frame_rate
from .effects import Size

Quality = typing.Literal["draft", "good", "best"]
_DRAFT_SIDE = 540
_X264 = {"draft": ("ultrafast", 28), "good": ("veryfast", 19), "best": ("medium", 15)}
_NVENC = {"draft": ("p2", 32), "good": ("p5", 21), "best": ("p6", 17)}


class SavedGraph(pydantic.BaseModel):
    name: str
    doc: FilterGraphDoc


class RenderPlan(pydantic.BaseModel):
    '''A project as it was when the render was requested, with the files it uses.'''

    doc: ProjectDoc
    clip_files: list[str]  # absolute, one for each clip
    music_files: list[str]
    graphs: dict[str, SavedGraph]

    def refs(self) -> dict[str, GraphRef]:
        return {graph_id: GraphRef(name=g.name, doc=g.doc) for graph_id, g in self.graphs.items()}


def clip_frames(durations: Sequence[float], rate: Fraction) -> list[int]:
    '''How many frames each clip gets. Rounding is spread out, so that it doesn't add up and shift the music.'''
    result: list[int] = []
    elapsed, used = 0.0, 0
    for duration in durations:
        elapsed += duration
        frames = max(1, round(elapsed * rate) - used)
        result.append(frames)
        used += frames
    return result


def draft_frame(frame: ProjectFrame) -> ProjectFrame:
    scale = min(1.0, _DRAFT_SIDE / min(frame.width, frame.height))
    return frame.model_copy(update={k: max(64, round(getattr(frame, k) * scale / 2) * 2) for k in ("width", "height")})


def _encoder(quality: Quality, use_cuda: bool) -> dict[str, typing.Any]:
    if use_cuda:
        preset, cq = _NVENC[quality]
        return {"c_v": "h264_nvenc", "preset": preset, "other_args": [("rc", "vbr"), ("cq", str(cq)), ("b:v", "0")]}
    preset, crf = _X264[quality]
    return {"c_v": "libx264", "preset": preset, "crf": crf}


def music_filters(track: ProjectMusic, total: float, source: str, label: str) -> str | None:
    '''The filters that place a piece of music in a video of `total` seconds; None if it would start after its end.'''
    length = total - track.at if track.loop else min(track.end - track.start, total - track.at)
    if length <= 0:
        return None
    steps = [
        f"aresample={AUDIO_RATE}", "aformat=sample_fmts=fltp:channel_layouts=stereo",
        f"atrim=start={track.start:.4f}:end={track.end:.4f}", "asetpts=PTS-STARTPTS",
    ]
    if track.loop:
        steps.append(f"aloop=loop=-1:size={round((track.end - track.start) * AUDIO_RATE)}")
    steps += [f"atrim=end={length:.4f}", f"volume={track.volume:.4f}"]
    if fade_in := min(track.fade_in, length):
        steps.append(f"afade=type=in:start_time=0:duration={fade_in:.4f}")
    if fade_out := min(track.fade_out, length):
        steps.append(f"afade=type=out:start_time={length - fade_out:.4f}:duration={fade_out:.4f}")
    steps.append(f"adelay=delays={round(track.at * AUDIO_RATE)}S:all=1")
    return f"[{source}]{','.join(steps)}[{label}]"


class ProjectRenderHandler(_Base):
    def __init__(self, deps: MediaJobDeps, catalog: FilterCatalog):
        super().__init__(deps)
        self.catalog = catalog

    async def execute(self, job_id: str, ctx: JobContext) -> str | None:
        params = (await self._record(job_id)).params
        plan = RenderPlan.model_validate(params["plan"])
        output = self._target(str(params["output"]))
        overwrite = bool(params["overwrite"])
        sources = [Path(p) for p in dict.fromkeys([*plan.clip_files, *plan.music_files])]
        for source in sources:
            if self.deps.libraries.find(source) is None or not source.is_file():
                raise PermanentJobError(
                    f"{self._display(source)} was moved or deleted. Open the project and render it again.", code="not_found",
                )
        # Held together with the sources, so that no other job moves them halfway through. Renders can run side by side.
        async with self._locked(ctx, [output.parent, *sources], exclusive=False):
            if output.exists() and not overwrite:
                raise PermanentJobError(f"Output already exists: {self._rel(output)}", code="output_exists")
            result = await self._render(
                job_id, plan, output, "draft" if params["quality"] == "draft" else "best" if params["quality"] == "best" else "good",
                bool(params["use_cuda"]), ctx,
            )
        folder = await self._outermost_unindexed(output.parent)
        async with self._locked(ctx, [folder], exclusive=True):
            result["reindex"] = await self._reindex(folder, ctx, 95, 100)
        await self.deps.records.set_result(job_id, result)
        return None

    async def _render(
        self, job_id: str, plan: RenderPlan, output: Path, quality: Quality, use_cuda: bool, ctx: JobContext,
    ) -> Result:
        warnings: list[str] = []
        probes: dict[str, JoinClip] = {}
        for i, file in enumerate(dict.fromkeys(plan.clip_files), 1):
            try:
                probes[file] = await asyncio.to_thread(probe_join_clip, file)
            except FFMPEGError as e:
                raise PermanentJobError(f"{self._display(Path(file))} can't be read, so nothing was rendered.", code="unreadable_clip") from e
            await ctx.checkpoint(0, f"Reading videos {i}")

        clips = [self._within(clip, probes[file], warnings) for clip, file in zip(plan.doc.clips, plan.clip_files)]
        frame = draft_frame(plan.doc.frame) if quality == "draft" else plan.doc.frame
        rate = frame_rate(frame)
        counts = clip_frames([c.duration for c in clips], rate)
        total = float(sum(counts) / rate)
        with_audio = bool(plan.music_files) or any(p.has_audio for p in probes.values())
        if any(p.high_bit_depth for p in probes.values()):
            warnings.append("Some videos are 10-bit or HDR; the rendered one is 8-bit.")
        ctx.log(f"Rendering {len(clips)} clips, {total:.2f} s, {frame.width}x{frame.height} at {float(rate):.2f} fps")

        output.parent.mkdir(parents=True, exist_ok=True)
        # Next to the output, since this can be many GB. Named after the job so that a retry clears an earlier attempt.
        tmp_dir = output.parent / f".{job_id[:8]}.render.tmp"
        try:
            await asyncio.to_thread(shutil.rmtree, tmp_dir, True)
            tmp_dir.mkdir()
            segments = [tmp_dir / f"clip_{i:05}.mov" for i in range(len(clips))]
            encoder = _encoder(quality, use_cuda)
            refs = plan.refs()

            async def one(i: int, done: list[float]) -> None:
                probe = probes[plan.clip_files[i]]
                await self._segment(
                    clips[i], probe, frame, counts[i], segments[i], encoder, refs, with_audio, use_cuda, warnings, ctx,
                    lambda seconds: done.__setitem__(i, seconds),
                )
                done[i] = float(counts[i] / rate)
                ctx.log(f"[{i + 1}/{len(clips)}] {self._display(probe.path)} {clips[i].start:.2f}-{clips[i].end:.2f} s")

            await self._all_clips(len(clips), one, total, use_cuda, ctx)
            await ctx.checkpoint(90, "Joining clips and mixing the sound", force=True)
            joined = tmp_dir / "joined.mp4"
            await ctx.run_in_thread(self._join, plan, segments, joined, tmp_dir / "list.txt", total, with_audio)
            await asyncio.to_thread(
                verify_join, joined, duration=total, frames=sum(counts), width=frame.width, height=frame.height, clips=len(clips),
            )
            os.replace(joined, output)
        except InvalidProjectError as e:
            raise PermanentJobError(str(e), code="invalid_project") from e
        except FFMPEGError as e:
            code = "incomplete_join" if isinstance(e, JoinMismatchError) else "ffmpeg_failed"
            raise PermanentJobError(f"The clips could not be joined: {e}", code=code) from e
        finally:
            await asyncio.to_thread(shutil.rmtree, tmp_dir, True)
        for warning in warnings:
            ctx.log(f"Note: {warning}")
        ctx.log(f"Created {self._rel(output)}")
        return {
            "output": self._rel(output), "clips": len(clips), "duration": round(total, 3),
            "width": frame.width, "height": frame.height, "fps": round(float(rate), 3), "warnings": _capped(warnings),
        }

    def _within(self, clip: ProjectClip, probe: JoinClip, warnings: list[str]) -> ProjectClip:
        '''The clip without the part that lies after the end of the video.'''
        if clip.end <= probe.duration + 0.001:
            return clip
        if clip.start >= probe.duration - 0.05:
            raise PermanentJobError(
                f"{self._display(probe.path)} is only {probe.duration:.1f} s long, but a clip starts at {clip.start:.1f} s.",
                code="invalid_project",
            )
        if clip.end > probe.duration + 0.25:
            warnings.append(f"{self._display(probe.path)} ends at {probe.duration:.1f} s, before the end of its clip.")
        return clip.model_copy(update={"end": probe.duration})

    @staticmethod
    async def _all_clips(count: int, one: Callable[[int, list[float]], Awaitable[None]], total: float, use_cuda: bool, ctx: JobContext) -> None:
        limit = asyncio.Semaphore(2 if use_cuda else max(1, min(4, (os.cpu_count() or 1) // 4)))
        done = [0.0] * count

        async def limited(i: int) -> None:
            async with limit:
                await one(i, done)

        tasks = {asyncio.create_task(limited(i)) for i in range(count)}
        pending = set(tasks)
        try:
            while pending:
                finished, pending = await asyncio.wait(pending, timeout=1.0, return_when=asyncio.FIRST_COMPLETED)
                for task in finished:
                    task.result()
                await ctx.checkpoint(90 * sum(done) / total, f"Rendering clips: {count - len(pending)} of {count} done")
        finally:
            for task in tasks:
                task.cancel()
            # Their ffmpeg processes have to be gone before the folder they write to is removed.
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _segment(
        self, clip: ProjectClip, probe: JoinClip, frame: ProjectFrame, frames: int, output: Path,
        encoder: dict[str, typing.Any], refs: dict[str, GraphRef], with_audio: bool, use_cuda: bool, warnings: list[str],
        ctx: JobContext, on_progress: Callable[[float], None],
    ) -> None:
        name = self._display(probe.path)
        seconds = float(frames / frame_rate(frame))
        sound = output.with_suffix(".pcm")
        has_sound = with_audio and probe.has_audio and not clip.muted and clip.volume > 0
        if has_sound and not await self._sound(clip, probe.path, seconds, sound, ctx):
            has_sound = False
            warnings.append(f"The sound of {name} can't be read; its clip is silent.")
        graph = await asyncio.to_thread(
            clip_graph, clip, frame, frames, Size(probe.width, probe.height), self.catalog, refs,
            sound="file" if has_sound else "silence" if with_audio else None,
        )
        source = ffinput(
            probe.path, ss=f"{clip.start:.4f}", t=f"{clip.end - clip.start:.4f}", hwaccel="cuda" if use_cuda else None,
        )
        audio: dict[str, typing.Any] = {"c_a": "pcm_s16le"} if with_audio else {}
        command = FFMPEG(
            inputs=[source if i.node == "clip" else ffinput(sound, f="s16le", ar=str(AUDIO_RATE), ac=CHANNELS) for i in graph.inputs],
            outputs=[ffoutput(
                output, y=True, maps=graph.outputs[0].maps, vframes=frames, t=f"{seconds:.6f}",
                **audio, **encoder,
            )],
            filter_complex=graph.filter_complex, loglevel="error", progress="pipe:1", other_flags=["nostdin"],
        )

        async def progress(done: float, speed: str) -> None:
            on_progress(min(done, seconds))

        code, tail = await run_ffmpeg(command.build_command(), progress, ctx.log)
        if code or not output.exists():
            raise PermanentJobError(f"ffmpeg failed on a clip of {name}: {failure_reason(code, tail)}", code="ffmpeg_failed")
        sound.unlink(missing_ok=True)

    @staticmethod
    async def _sound(clip: ProjectClip, path: Path, seconds: float, output: Path, ctx: JobContext) -> bool:
        '''Write the clip's sound at the clip's speed, as raw samples. False if it can't be read.'''
        original = output.with_suffix(".source.pcm")
        command = FFMPEG(
            inputs=[ffinput(path, ss=f"{clip.start:.4f}", t=f"{clip.end - clip.start:.4f}")],
            outputs=[ffoutput(
                original, y=True, maps=["0:a:0"], a_f=f"aresample={AUDIO_RATE}:async=1:first_pts=0",
                f="s16le", c_a="pcm_s16le", ac=CHANNELS,
            )],
            loglevel="error", progress="pipe:1", other_flags=["nostdin"],
        )

        async def ignore(done: float, speed: str) -> None: ...

        code, _ = await run_ffmpeg(command.build_command(), ignore, ctx.log)
        if code or not original.exists():
            return False
        pieces = clip.curve.pieces(clip.start, clip.end)
        if all(abs(p.speed - 1) < 1e-6 for p in pieces):
            original.replace(output)
        else:
            await ctx.run_in_thread(follow_speed, original, output, pieces, round(seconds * AUDIO_RATE), AUDIO_RATE)
            original.unlink()
        return True

    @staticmethod
    def _join(plan: RenderPlan, segments: list[Path], output: Path, list_file: Path, total: float, with_audio: bool) -> None:
        # The segments have plain names in the same folder, so nothing has to be escaped.
        list_file.write_text("".join(f"file {p.name}\n" for p in segments))
        inputs = [ffinput(list_file, f="concat")]
        filters: list[str] = []
        labels: list[str] = []
        if with_audio:
            filters.append(f"[0:a]volume={plan.doc.clip_volume:.4f}[clips]")
            labels.append("[clips]")
            for track, file in zip(plan.doc.music, plan.music_files):
                label = f"music{len(inputs)}"
                if (text := music_filters(track, total, f"{len(inputs)}:a:0", label)) is not None:
                    inputs.append(ffinput(file))
                    filters.append(text)
                    labels.append(f"[{label}]")
            filters.append(
                f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:normalize=0,alimiter=limit=0.97:level=0[mix]"
            )
        sound: dict[str, typing.Any] = {"c_a": "aac", "b_a": "256k", "ar": AUDIO_RATE} if with_audio else {}
        FFMPEG(
            inputs=inputs,
            outputs=[ffoutput(
                output, y=True, maps=["0:v:0", *(["[mix]"] if with_audio else [])], c_v="copy", movflags="+faststart", **sound,
            )],
            filter_complex=";".join(filters) or None, loglevel="error", other_flags=["nostdin"],
        ).run()
