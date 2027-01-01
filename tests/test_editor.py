"""The video editor: speed curves, effects, projects, and rendering with real ffmpeg.

Tests that need a database use a disposable MongoDB at TEST_MONGODB_URL.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import numpy as np
import pymongo
import pytest

from apps.api.composition import Services
from mediatools.application import (
    InvalidJobRequestError,
    InvalidProjectError,
    ProjectConflictError,
)
from mediatools.application.editor.clip_graph import still_graph
from mediatools.application.editor.effects import EFFECTS, Size
from mediatools.application.editor.render import clip_frames
from mediatools.contracts import ReindexRequest
from mediatools.contracts.editor import (
    ClipEffect,
    ProjectAddRequest,
    ProjectClip,
    ProjectCreateRequest,
    ProjectDoc,
    ProjectFrame,
    ProjectMusic,
    ProjectRenderRequest,
    ProjectSaveRequest,
    SpeedPoint,
    StillRequest,
)
from mediatools.contracts.studio import GraphSaveRequest
from mediatools.jobs import JobStatus
from mediatools.video.ffmpeg import FFMPEG, ffinput, ffoutput
from mediatools.video.ffmpeg.core.probe import probe_dict
from mediatools.video.ffmpeg.filtergraph import FilterCatalog, import_command
from mediatools.video.speed_curve import CurvePoint, SpeedCurve
from tests.test_media_jobs import (  # noqa: F401  (fixtures)
    MONGO_URL,
    dominant_channels,
    make_solid,
    run_services,
    tree,
    video_cache,
)

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
needs_mongo = pytest.mark.skipif(not MONGO_URL or shutil.which("ffmpeg") is None, reason="needs TEST_MONGODB_URL and ffmpeg")

SMALL = ProjectFrame(width=64, height=48, fps=20)


def curve(*points: tuple) -> SpeedCurve:
    return SpeedCurve.of(CurvePoint(*p) for p in points)


# ---------------------------------------------------------------- speed


def test_constant_speed_and_jumps_have_exact_durations():
    assert curve((0, 2)).duration(1, 5) == pytest.approx(2)
    jump = curve((0, 1, "hold"), (2, 0.5, "hold"), (3, 4))
    assert jump.duration(0, 7) == pytest.approx(2 + 2 + 1)
    assert [jump.speed_at(t) for t in (1.99, 2, 2.99, 3)] == [1, 0.5, 0.5, 4]


def test_speed_points_accept_the_full_editor_range():
    assert SpeedPoint(at=0, speed=0.02).speed == 0.02
    assert SpeedPoint(at=0, speed=50).speed == 50
    with pytest.raises(ValueError):
        SpeedPoint(at=0, speed=0.019)
    with pytest.raises(ValueError):
        SpeedPoint(at=0, speed=50.01)


@pytest.mark.parametrize("shape", ["smooth", "linear"])
def test_ramp_duration_is_the_integral_of_the_speed(shape: str):
    ramp = curve((1, 0.25, shape), (3, 4))
    times = np.linspace(0, 5, 200_001)
    slowness = np.array([1 / ramp.speed_at(t) for t in times])
    assert ramp.duration(0, 5) == pytest.approx(float(np.trapezoid(slowness, times)), abs=1e-3)
    assert ramp.speed_at(2) == pytest.approx(1)  # halfway between 1/4 and 4
    # Cutting a clip in two, even inside the ramp, doesn't change how long it plays.
    assert ramp.duration(0, 1.7) + ramp.duration(1.7, 5) == pytest.approx(ramp.duration(0, 5), abs=2e-3)


def test_frame_rounding_does_not_add_up():
    counts = clip_frames([0.51] * 300, Fraction(30))
    assert sum(counts) == round(0.51 * 300 * 30)
    assert set(counts) == {15, 16}


# ---------------------------------------------------------------- effects


def clip_of(**changes) -> ProjectClip:
    return ProjectClip(**{"id": "c", "hash": "h", "path": "p", "start": 0, "end": 1, **changes})


@needs_ffmpeg
@pytest.mark.parametrize("fit", ["contain", "cover", "blur"])
@pytest.mark.parametrize("kind", EFFECTS)
def test_every_effect_works_at_its_limits(kind: str, fit: str, tmp_path: Path):
    make_solid(tmp_path / "in.mp4", "red", 0.2, "96x64", 10, audio=False)
    info = EFFECTS[kind].info
    for limit in ("min", "max"):
        params = {p.name: getattr(p, limit) if p.type == "number" else p.options[-1].value if p.type == "choice" else "It's 5:00, [ok]; 100% \\o/"
                  for p in info.params}
        clip = clip_of(fit=fit, effects=[ClipEffect(id="e", kind=kind, params=params)])
        graph = still_graph(clip, SMALL, 48, Size(96, 64), FilterCatalog(), {})
        FFMPEG(
            inputs=[ffinput(tmp_path / "in.mp4")],
            outputs=[ffoutput(tmp_path / "out.png", y=True, maps=graph.outputs[0].maps, vframes=1)],
            filter_complex=graph.filter_complex, loglevel="error",
        ).run()
        stream = probe_dict(tmp_path / "out.png")["streams"][0]
        assert (stream["width"], stream["height"]) == (64, 48)


@needs_ffmpeg
@pytest.mark.parametrize("effect", [
    {"kind": "nope"}, {"kind": "blur", "params": {"amount": 1000}}, {"kind": "blur", "params": {"amount": "1:enable=0"}},
    {"kind": "blur", "params": {"sigma": 3}}, {"kind": "turn", "params": {"rotate": "45"}},
    {"kind": "text", "params": {"text": "{name}"}}, {"kind": "graph", "graph_id": "gone"},
])
def test_bad_effects_are_refused(effect: dict):
    with pytest.raises(InvalidProjectError):
        still_graph(clip_of(effects=[ClipEffect(id="e", **effect)]), SMALL, 48, Size(96, 64), FilterCatalog(), {})


# ---------------------------------------------------------------- projects and rendering


def pcm(path: Path) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", "48000", "-f", "f32le", "-"], check=True, capture_output=True,
    ).stdout
    return np.frombuffer(raw, np.float32)


def level(path: Path, start: float, end: float) -> float:
    return float(np.sqrt(np.mean(pcm(path)[int(start * 48000):int(end * 48000)] ** 2)))


async def index(s: Services) -> None:
    await s.media_jobs.submit(ReindexRequest(path="media"))
    await s.worker.run_once()


async def save(s: Services, project_id: str, doc: ProjectDoc) -> None:
    view = await s.editor.get(project_id)
    await s.editor.save(project_id, ProjectSaveRequest(name=view.name, doc=doc, revision=view.revision))


async def render(s: Services, project_id: str, **options) -> dict:
    job = await s.editor.render(project_id, ProjectRenderRequest(**{"output": "media/made/out.mp4", "overwrite": True, **options}))
    await s.worker.run_once()
    view = await s.media_jobs.get(job.id)
    assert JobStatus(view.job.status) is JobStatus.SUCCEEDED, view.job.error_message
    assert view.result is not None
    return view.result


@needs_mongo
def test_render_cuts_speeds_up_and_orders_clips(tree: dict[str, Path]):  # noqa: F811
    root = tree["root"]
    make_solid(root / "red.mp4", "red", 3, "64x48", 20, audio=True)
    make_solid(root / "green.mkv", "lime", 2, "48x96", 10, audio=False)
    make_solid(root / "blue.mp4", "blue", 2, "128x96", 30, audio=True)
    sound = root / "music" / "tone.wav"
    sound.parent.mkdir()
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=880:duration=1", str(sound)], check=True)

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await index(s)
        project = await s.editor.create(ProjectCreateRequest(name="Trip", paths=["media/red.mp4", "media/green.mkv", "media/blue.mp4"]))
        view = await s.editor.get(project.id)
        red, green, blue = view.doc.clips
        assert (red.start, round(red.end)) == (0, 3)
        assert view.doc.frame == ProjectFrame(width=64, height=48, fps=24)  # like the first video
        track = (await s.editor.audio_files()).items[0]
        doc = ProjectDoc(
            frame=SMALL,
            clips=[
                blue.model_copy(update={"start": 0.5, "end": 1.5, "muted": True}),  # 1 s, silent
                red.model_copy(update={"end": 2, "speed": [SpeedPoint(at=0, speed=2)]}),  # 1 s
                green.model_copy(update={"end": 0.5, "speed": [SpeedPoint(at=0, speed=0.5)]}),  # 1 s, no sound
            ],
            music=[ProjectMusic(id="m", entry_id=track.entry_id, path=track.path, at=2.25, start=0.25, end=0.75, loop=False)],
        )
        await save(s, project.id, doc)
        made = root / "made" / "out.mp4"
        result = await render(s, project.id)
        assert (result["clips"], result["duration"], result["width"], result["height"]) == (3, 3.0, 64, 48)
        assert dominant_channels(made) == "b" * 20 + "r" * 20 + "g" * 20
        assert level(made, 0.1, 0.9) < 1e-3
        assert level(made, 1.1, 1.9) > 0.03
        assert level(made, 2.05, 2.2) < 1e-3
        assert level(made, 2.3, 2.7) > 0.03
        assert level(made, 2.8, 2.98) < 1e-3
        assert [p.name for p in made.parent.iterdir()] == ["out.mp4"]
        assert [v.file_name for v in (await s.gallery.directory_page("media/made")).vids] == ["out.mp4"]

        looped = doc.model_copy(update={"music": [doc.music[0].model_copy(update={"loop": True, "fade_out": 0.0})]})
        await save(s, project.id, looped)
        await render(s, project.id, quality="draft")
        assert level(made, 2.8, 2.98) > 0.03

        with pytest.raises(InvalidJobRequestError, match="already exists"):
            await s.editor.render(project.id, ProjectRenderRequest(output="media/made/out.mp4"))
        with pytest.raises(InvalidJobRequestError, match="can't replace"):
            await s.editor.render(project.id, ProjectRenderRequest(output="media/red.mp4", overwrite=True))
        listed = (await s.media_jobs.list(kind="project")).items[0]
        assert "plan" not in listed.params and listed.params["project_id"] == project.id

    run_services(tree, body)


@needs_mongo
def test_picture_and_sound_stay_together_through_speed_ramps(tree: dict[str, Path]):  # noqa: F811
    '''The source flashes and beeps at the same moment, once a second.'''
    source = tree["root"] / "flash.mp4"
    subprocess.run([
        "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
        "color=black:s=64x48:r=60:d=12,geq=lum='if(lt(mod(T\\,1)\\,0.034)\\,235\\,16)':cb=128:cr=128",
        "-f", "lavfi", "-i", "aevalsrc='if(lt(mod(t,1),0.07),0.9*sin(2*PI*2000*t),0)':s=48000:d=12",
        "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", str(source.with_suffix(".mov")),
    ], check=True)

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await index(s)
        project = await s.editor.create(ProjectCreateRequest(paths=["media/flash.mov"]))
        [clip] = (await s.editor.get(project.id)).doc.clips
        ramp = clip.model_copy(update={"start": 0.5, "end": 11.9, "speed": [
            SpeedPoint(at=3, speed=1), SpeedPoint(at=4, speed=0.25), SpeedPoint(at=6, speed=0.25), SpeedPoint(at=7, speed=3),
        ]})
        # The second clip shows that the first one has exactly the planned length.
        await save(s, project.id, ProjectDoc(frame=ProjectFrame(width=64, height=48, fps=60), clips=[ramp, ramp.model_copy(update={"id": "b"})]))
        result = await render(s, project.id)
        made = tree["root"] / "made" / "out.mp4"
        assert result["duration"] == pytest.approx(2 * ramp.duration, abs=0.02)

        raw = subprocess.run(  # noqa: ASYNC221
            ["ffmpeg", "-loglevel", "error", "-i", str(made), "-vf", "scale=1:1,format=gray", "-f", "rawvideo", "-"],
                             check=True, capture_output=True).stdout
        light = np.frombuffer(raw, np.uint8) > 100
        flashes = (np.flatnonzero(light[1:] & ~light[:-1]) + 1) / 60
        loud = np.flatnonzero(np.abs(pcm(made)) > 0.25) / 48000
        beeps = loud[np.diff(loud, prepend=-1.0) > 0.1]
        expected = [n * ramp.duration + ramp.curve.duration(0.5, t) for n in (0, 1) for t in range(1, 12)]
        assert len(flashes) == len(beeps) == len(expected)
        assert np.abs(flashes - expected).max() < 0.03
        # Sound is stretched in blocks, so in slow motion it can start a little early.
        slow = np.array([ramp.curve.speed_at(t) < 1 for _ in (0, 1) for t in range(1, 12)])
        assert np.abs(beeps - expected)[~slow].max() < 0.02
        assert np.abs(beeps - expected)[slow].max() < 0.08

    run_services(tree, body)


@needs_mongo
def test_saved_graphs_are_effects_and_are_rendered_as_they_were(tree: dict[str, Path]):  # noqa: F811
    make_solid(tree["root"] / "red.mp4", "red", 1, "64x48", 20, audio=True)
    make_solid(tree["root"] / "still.mp4", "red", 1, "64x48", 20, audio=False)

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        async def graph(name: str, command: str) -> str:
            doc, issues = import_command(command, s.editor.catalog)
            assert not [i for i in issues if i.level == "error"]
            return (await s.studio.create_graph(GraphSaveRequest(name=name, graph=doc))).id

        await index(s)
        blue = await graph("To blue", 'ffmpeg -i in.mp4 -vf "colorchannelmixer=rr=0:br=1" -c:a copy out.mp4')
        quiet = await graph("Quiet", 'ffmpeg -i in.mp4 -af "volume=0" -c:v copy out.mp4')
        slow = await graph("Slow", 'ffmpeg -i in.mp4 -vf "setpts=PTS*2" out.mp4')
        await graph("Two inputs", 'ffmpeg -i a.mp4 -i b.mp4 -filter_complex "[0:v][1:v]hstack[v]" -map "[v]" out.mp4')
        offered = {g.name: g.warning for g in (await s.editor.effects()).graphs}
        assert offered.keys() == {"To blue", "Quiet", "Slow"}
        assert offered["Slow"] and not offered["To blue"]

        project = await s.editor.create(ProjectCreateRequest(paths=["media/red.mp4", "media/red.mp4", "media/still.mp4"]))
        clips = (await s.editor.get(project.id)).doc.clips

        def using(clip: ProjectClip, *ids: str) -> ProjectClip:
            return clip.model_copy(update={"effects": [ClipEffect(id=f"e{i}", kind="graph", graph_id=g) for i, g in enumerate(ids)]})

        await save(s, project.id, ProjectDoc(frame=SMALL, clips=[using(clips[0], blue), using(clips[1], quiet), using(clips[2], blue, quiet, slow)]))
        picture = await s.editor.still(StillRequest(clip=using(clips[0], blue), frame=SMALL, at=0.5, height=64))
        assert picture.startswith(b"\xff\xd8")

        job = await s.editor.render(project.id, ProjectRenderRequest(output="media/out.mp4"))
        await s.studio.delete_graph(blue)
        await s.worker.run_once()
        view = await s.media_jobs.get(job.id)
        assert view.job.status == "succeeded", view.job.error_message
        made = tree["root"] / "out.mp4"
        assert dominant_channels(made) == "b" * 20 + "r" * 20 + "b" * 20
        assert level(made, 0.1, 0.9) > 0.03
        assert level(made, 1.1, 2.9) < 1e-3
        with pytest.raises(InvalidJobRequestError, match="Clip 1: .*no longer exists"):
            await s.editor.render(project.id, ProjectRenderRequest(output="media/again.mp4"))

    run_services(tree, body)


@needs_mongo
def test_projects_follow_media_and_refuse_outdated_saves(tree: dict[str, Path]):  # noqa: F811
    (tree["root"] / "song.mp3").write_bytes(b"not really music")

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await index(s)
        project = await s.editor.create(ProjectCreateRequest(paths=["media/trip2"]))
        first = await s.editor.get(project.id)
        assert (await s.editor.add(project.id, ProjectAddRequest(paths=["media/b/clip2.mkv"]))).added == 1
        with pytest.raises(ProjectConflictError):
            await s.editor.save(project.id, ProjectSaveRequest(name="Old", doc=first.doc, revision=first.revision))
        song = (await s.editor.audio_files()).items[0]
        clips = (await s.editor.get(project.id)).doc.clips
        await save(s, project.id, ProjectDoc(clips=clips, music=[ProjectMusic(id="m", entry_id=song.entry_id, path=song.path, end=1)]))

        await s.gallery_tree.move(["media/trip2/y.mp4", "media/song.mp3"], "media/elsewhere")
        await s.gallery_tree.rename("media/elsewhere/song.mp3", "renamed.mp3")
        await s.gallery_tree.remove(["media/b/clip2.mkv"])
        view = await s.editor.get(project.id)
        assert [c.path for c in view.doc.clips] == ["media/elsewhere/y.mp4", "media/b/clip2.mkv"]
        assert view.videos.keys() == {view.doc.clips[0].hash}
        assert view.doc.music[0].path == "media/elsewhere/renamed.mp3"
        with pytest.raises(InvalidJobRequestError, match="Clip 2 can't be found"):
            await s.editor.render(project.id, ProjectRenderRequest(output="media/out.mp4"))

        found = await s.editor.browse(".", "else Y.MP4")
        assert [v.vid_path_rel for v in found.videos] == ["media/elsewhere/y.mp4"]
        assert "elsewhere" in [f.name for f in (await s.editor.browse("media")).folders]

    run_services(tree, body)


# ---------------------------------------------------------------- browser


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_browser_calculates_the_same_speeds():
    cases = [
        ([(0, 1)], 0, 5), ([(1, 0.25), (3, 4)], 0, 5), ([(1, 0.25, "linear"), (3, 4)], 1.7, 2.9),
        ([(0, 1, "hold"), (2, 0.5), (3, 3), (4, 3), (6, 0.1)], 0.3, 7),
    ]
    script = """
        import { SpeedCurve } from './apps/api/static/editor/speed.js';
        const cases = JSON.parse(process.argv[1]);
        console.log(JSON.stringify(cases.map(([points, start, end]) => {
            const map = new SpeedCurve(points.map(([at, speed, shape = 'smooth']) => ({ at, speed, shape }))).map(start, end);
            const middle = (start + end) / 2;
            return [map.duration, map.toOutput(middle), map.toSource(map.toOutput(middle))];
        })));
    """
    out = subprocess.run(["node", "--input-type=module", "-e", script, json.dumps(cases)], check=True, capture_output=True, text=True).stdout
    for (points, start, end), (duration, half, back) in zip(cases, json.loads(out), strict=True):
        assert duration == pytest.approx(curve(*points).duration(start, end), abs=1e-9)
        assert half == pytest.approx(curve(*points).duration(start, (start + end) / 2), abs=2e-3)
        assert back == pytest.approx((start + end) / 2)
