"""End-to-end tests for media jobs: real ffmpeg, a disposable MongoDB at TEST_MONGODB_URL, temp directories."""
from __future__ import annotations

import asyncio
import datetime
import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

import pymongo
import pytest

from apps.api.composition import Services, build_services
from apps.api.settings import ServerConfig, Settings
from mediatools.ai.transcribe import TranscriptionResult, TranscriptionSegment
from mediatools.application import (
    DirectoryNotIndexedError,
    InvalidJobRequestError,
    LibraryConflictError,
)
from mediatools.contracts import (
    CleanupRequest,
    CompilationRequest,
    ConvertMp4Request,
    DeleteItemRequest,
    LibraryAddRequest,
    MoveItemRequest,
    MoveRequest,
    OpticalFlowRequest,
    ReindexRequest,
    SettingsUpdate,
    SubtitleCue,
    SubtitleTrack,
    ThumbnailsRequest,
    TranscribeRequest,
)
from mediatools.index_db import MediaJobRecord, index_hash_func
from mediatools.jobs import JobStatus
from mediatools.video.ffmpeg.core.probe import probe_dict

MONGO_URL = os.environ.get("TEST_MONGODB_URL")
pytestmark = [
    pytest.mark.skipif(not MONGO_URL, reason="TEST_MONGODB_URL not set"),
    pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed"),
]


def make_video(path: Path, seconds: float, size: str = "64x48") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={size}:rate=10",
         "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )


@pytest.fixture(scope="module")
def video_cache(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    d = tmp_path_factory.mktemp("videos")
    specs = {"v1": (1.0, "mp4"), "v2": (1.2, "mp4"), "v3": (1.4, "mp4"), "v4": (1.6, "mkv"),
             "v5": (1.8, "mp4"), "v6": (2.0, "mp4"), "v7": (2.2, "mp4"), "v8": (2.4, "mp4")}
    out = {}
    for name, (secs, ext) in specs.items():
        out[name] = d / f"{name}.{ext}"
        make_video(out[name], secs)
    return out


@pytest.fixture
def tree(tmp_path: Path, video_cache: dict[str, Path]) -> dict[str, Path]:
    root, thumbs, incoming = tmp_path / "media", tmp_path / "thumbs", tmp_path / "incoming"
    for p in (root, thumbs, incoming):
        p.mkdir()
    def cp(name: str, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(video_cache[name], dst)

    cp("v1", root / "a" / "clip1.mp4")
    cp("v1", root / "a" / "clip1_copy.mp4")
    (root / "a" / "empty.mp4").write_bytes(b"")
    (root / "a" / "bad.mp4").write_bytes(b"not a video" * 200)
    cp("v4", root / "b" / "clip2.mkv")
    cp("v2", root / "trip" / "x.mp4")
    cp("v3", root / "trip2" / "y.mp4")
    batch = incoming / "batch"
    cp("v5", batch / "new1.mp4")
    cp("v6", batch / "sub" / "new2.mp4")
    cp("v7", batch / "dupe.mp4")
    cp("v7", root / "trip" / "batch" / "dupe.mp4")
    cp("v8", batch / "conflict.mp4")
    (root / "trip" / "batch" / "conflict.mp4").write_bytes(b"different")
    return {
        "root": root, "thumbs": thumbs, "incoming": incoming, "batch": batch,
        "flow_cache": tmp_path / "flow_cache",
    }


def settings_for(tree: dict[str, Path], db_name: str, **extra: object) -> Settings:
    startup = {
        k: v for k, v in extra.items()
        if k in {"site_run_worker", "site_port", "site_allowed_roots", "site_library_roots", "gemini_api_key"}
    }
    return Settings(site_mongodb_url=MONGO_URL, site_database_name=db_name, **startup)


async def configure_services(services: Services, tree: dict[str, Path], extra: dict[str, object]) -> None:
    values: dict[str, object] = {
        "thumb_path": str(tree["thumbs"]),
        "copy_source_roots": [str(tree["incoming"])],
    }
    for setting, old in {
        "thumb_path": "site_thumb_path",
        "max_clip_duration": "site_max_clip_duration",
        "copy_source_roots": "site_copy_source_roots",
        "worker_concurrency": "site_worker_concurrency",
        "job_lease_seconds": "site_job_lease_seconds",
        "flow_cache_path": "site_flow_cache_path",
    }.items():
        if old in extra:
            raw = extra[old]
            if setting == "copy_source_roots":
                assert isinstance(raw, list)
                values[setting] = [str(path) for path in raw]
            elif isinstance(raw, Path):
                values[setting] = str(raw)
            else:
                values[setting] = raw
    await services.settings_admin.update(SettingsUpdate(**values))  # type: ignore[arg-type]
    await services.library_admin.add(LibraryAddRequest(path=str(tree["root"]), name="media", scan=False))


def run_services(
    tree: dict[str, Path],
    body: Callable[[Services, pymongo.AsyncMongoClient, str], Awaitable[None]],
    **extra: object,
) -> None:
    async def main() -> None:
        db_name = f"test_media_jobs_{uuid.uuid4().hex[:8]}"
        client: pymongo.AsyncMongoClient = pymongo.AsyncMongoClient(MONGO_URL)
        try:
            config = ServerConfig.from_settings(settings_for(tree, db_name, **extra))
            services = await build_services(config, client[db_name])
            await configure_services(services, tree, extra)
            await body(services, client, db_name)
        finally:
            await client.drop_database(db_name)
            await client.aclose()

    asyncio.run(main())


async def submit_and_run(services: Services, request: object) -> tuple[JobStatus, dict]:
    job = await services.media_jobs.submit(request)  # type: ignore[arg-type]
    await services.worker.run_once()
    view = await services.media_jobs.get(job.id)
    return JobStatus(view.job.status), {"view": view, "result": view.result or {}}


def test_reindex_subdir_tracks_stale_and_siblings(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        status, out = await submit_and_run(s, ReindexRequest(path="."))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        r = out["result"]
        assert r["directories"] == 6 and r["videos_new"] == 5  # clip1/clip1_copy share a hash
        assert r["error_count"] == 3  # empty.mp4, bad.mp4, trip/batch/conflict.mp4 can't be probed
        assert set(await s.gallery.list_directories()) == {"media", "media/a", "media/b", "media/trip", "media/trip/batch", "media/trip2"}
        log = [ln.message for ln in await s.job_manager.logs(out["view"].job.id, limit=1000)]
        assert any(m.startswith("Found 6 directories") for m in log)
        assert "[1/6] media: 0 videos, 0 images" in log
        assert sum(m.startswith("[") and "/6] " in m for m in log) == 6
        assert any("unreadable: media/a/bad.mp4" in m for m in log)
        assert log[-1] == "Finished"

        def disk_size(p: Path) -> int:
            return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())

        ftree = await s.browser.tree()
        by_path = {f.path: f for f in ftree.folders}
        assert ftree.total_size == disk_size(tree["root"]) == by_path["."].size
        assert by_path["media/trip"].size == disk_size(tree["root"] / "trip")
        assert by_path["media/trip/batch"].parent == "media/trip" and by_path["media/trip"].num_subdirs == 1
        assert round(by_path["media/a"].percent, 6) == round(100 * disk_size(tree["root"] / "a") / ftree.total_size, 6)
        assert (by_path["media/a"].num_videos, by_path["media/a"].files) == (4, 4)
        listing = await s.browser.files("media/trip/batch")
        assert [(f.name, f.size) for f in listing.files] == [
            ("conflict.mp4", 9), ("dupe.mp4", (tree["root"] / "trip/batch/dupe.mp4").stat().st_size),
        ]

        shutil.rmtree(tree["root"] / "trip" / "batch")
        status, out = await submit_and_run(s, ReindexRequest(path="media/trip"))
        assert status is JobStatus.SUCCEEDED and out["result"]["directories_removed"] == 1
        assert set(await s.gallery.list_directories()) == {"media", "media/a", "media/b", "media/trip", "media/trip2"}  # trip2 untouched
        page = await s.gallery.directory_page("media/trip")
        assert [v.vid_path_rel for v in page.vids] == ["media/trip/x.mp4"]

    run_services(tree, body)


def test_reindex_always_stores_embedded_subtitles(
    tree: dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    track = SubtitleTrack(
        index=2,
        title="English",
        language="en",
        codec="subrip",
        is_default=True,
        is_forced=False,
        cues=[SubtitleCue(start=0.125, end=1.5, text="Indexed caption")],
        webvtt=(
            "WEBVTT\n\n"
            "00:00:00.125 --> 00:00:01.500\n"
            "Indexed caption\n"
        ),
    )
    monkeypatch.setattr(
        "mediatools.application.media_jobs.handlers.extract_subtitle_tracks",
        lambda video: [track],
    )

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        status, out = await submit_and_run(
            s,
            ReindexRequest(path=".", extract_subtitles=False, subtitle_workers=2),
        )
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["subtitles"] == {
            "videos": 8,
            "extracted": 5,
            "skipped_existing": 0,
            "skipped_unavailable": 3,
            "tracks": 5,
            "cues": 5,
            "without_tracks": 0,
            "errors": [],
            "error_count": 0,
        }
        document = await s.gallery.videos.find_by_hash(
            index_hash_func(tree["root"] / "trip" / "x.mp4")
        )
        assert document.subtitles_indexed is True
        assert document.subtitle_tracks == [track]

        indexed = await s.gallery.indexed_subtitle_tracks("media/trip/x.mp4")
        assert indexed == [track]

        status, out = await submit_and_run(
            s, ReindexRequest(path=".")
        )
        assert status is JobStatus.SUCCEEDED
        assert out["result"]["subtitles"]["extracted"] == 0
        assert out["result"]["subtitles"]["skipped_existing"] == 5
        assert out["result"]["subtitles"]["skipped_unavailable"] == 3

        future = datetime.datetime.now(datetime.UTC).timestamp() + 5
        for path in tree["root"].rglob("*"):
            if path.is_file() and path.suffix.lower() in {".mp4", ".mkv"}:
                os.utime(path, (future, future))
        status, out = await submit_and_run(
            s, ReindexRequest(path=".")
        )
        assert status is JobStatus.SUCCEEDED
        assert out["result"]["subtitles"]["extracted"] == 5
        assert out["result"]["subtitles"]["skipped_existing"] == 0

    run_services(tree, body)


def test_overlapping_jobs_wait_disjoint_jobs_run_in_parallel(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        jobs = [
            await s.media_jobs.submit(ReindexRequest(path=".")),
            await s.media_jobs.submit(ReindexRequest(path="media/trip")),
            await s.media_jobs.submit(ThumbnailsRequest(path="media/a")),
        ]
        stop = asyncio.Event()
        run = asyncio.create_task(s.worker.run(stop))
        deadline = time.monotonic() + 60
        while any(j.status is not JobStatus.SUCCEEDED for j in [await s.job_manager.get(j.id) for j in jobs]):
            assert time.monotonic() < deadline
            await asyncio.sleep(0.1)
        stop.set()
        await asyncio.wait_for(run, 10)

        logs = {j.id: [ln.message for ln in await s.job_manager.logs(j.id, limit=1000)] for j in jobs}
        waited = [j for j in jobs if any(m.startswith("Waiting for another job") for m in logs[j.id])]
        assert len(waited) >= 1  # one of the overlapping rescans (. and trip) had to wait for the other
        attempts = [(await s.job_manager.get(j.id)).attempts for j in jobs]
        assert all(len(a) == 1 for a in attempts), attempts
        attempts = [a[0] for a in attempts]
        assert max(a.started_at for a in attempts) < min(a.finished_at for a in attempts if a.finished_at)

    run_services(tree, body)


def test_thumbnails_created_then_skipped(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        status, out = await submit_and_run(s, ThumbnailsRequest(path="media/trip", workers=2))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["created"] == 2 and out["result"]["error_count"] == 1  # batch/conflict.mp4 isn't a video
        gif = tree["thumbs"] / f"{index_hash_func(tree['root'] / 'trip' / 'x.mp4')}.gif"
        assert gif.stat().st_size > 0
        assert not list(tree["thumbs"].glob(".*tmp*"))
        status, out = await submit_and_run(s, ThumbnailsRequest(path="media/trip"))
        assert out["result"]["created"] == 0 and out["result"]["skipped_existing"] == 2

    run_services(tree, body)


def test_thumbnails_follow_the_settings(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        async def run(**request: object) -> str:
            status, out = await submit_and_run(s, ThumbnailsRequest(path="media/trip", **request))  # type: ignore[arg-type]
            assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
            return "\n".join(ln.message for ln in await s.job_manager.logs(out["view"].job.id, limit=1000))

        gif = tree["thumbs"] / f"{index_hash_func(tree['root'] / 'trip' / 'x.mp4')}.gif"
        await s.settings_admin.update(SettingsUpdate(thumb_width=120, thumb_duration=2.5, thumb_fps=8, thumb_workers=3))
        assert "with 3 parallel" in await run()
        made = probe_dict(gif)
        assert made["streams"][0]["width"] == 120 and float(made["format"]["duration"]) == pytest.approx(2.5, abs=0.3)
        assert gif.read_bytes().count(b"\x21\xf9\x04") == pytest.approx(20, abs=2)  # one control block per frame

        await s.settings_admin.update(SettingsUpdate(thumb_width=None))
        await run()
        assert probe_dict(gif)["streams"][0]["width"] == 120  # existing ones are only replaced on request
        assert "with 1 parallel" in await run(overwrite=True, workers=1)
        assert probe_dict(gif)["streams"][0]["width"] == 400

    run_services(tree, body)


def test_cleanup_dry_run_then_delete(tree: dict[str, Path]):
    a = tree["root"] / "a"

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        req = {"path": "media/a", "delete_empty": True, "delete_unprobable": True, "delete_duplicates": True}
        status, out = await submit_and_run(s, CleanupRequest(**req))
        r = out["result"]
        assert status is JobStatus.SUCCEEDED and r["dry_run"] is True and r["deleted"] == 0
        assert r["counts"] == {"empty": 1, "unprobable": 1, "duplicates": 1}
        assert r["duplicates"] == ["media/a/clip1.mp4 (kept clip1_copy.mp4)"]
        assert len(list(a.iterdir())) == 4

        status, out = await submit_and_run(s, CleanupRequest(**req, dry_run=False))
        assert status is JobStatus.SUCCEEDED and out["result"]["deleted"] == 3
        assert [p.name for p in a.iterdir()] == ["clip1_copy.mp4"]
        assert out["result"]["reindex"]["videos"] == 1

    run_services(tree, body)


def test_convert_mp4(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        status, out = await submit_and_run(s, ConvertMp4Request(path="media/b"))
        assert status is JobStatus.SUCCEEDED and out["result"]["converted"] == 1
        assert (tree["root"] / "b" / "clip2.mp4").stat().st_size > 0
        assert (tree["root"] / "b" / "clip2.mkv").exists()

    run_services(tree, body)


def test_move_from_inside_gallery_drops_source_entries(tree: dict[str, Path]):
    root = tree["root"]
    src = root / "a"

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        (src / "deep").mkdir()
        shutil.move(src / "clip1.mp4", src / "deep" / "clip1.mp4")
        await submit_and_run(s, ReindexRequest(path="."))
        assert {"media/a", "media/a/deep"} <= set(await s.gallery.list_directories())
        assert len((await s.gallery.directory_page("media/a")).vids) >= 1

        status, out = await submit_and_run(s, MoveRequest(source=str(src), dest="media/b/from_a"))
        r = out["result"]
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert r["source_removed"] is True and not src.exists()
        assert r["source_reindex"]["directories_removed"] == 2  # a and a/deep

        dirs = set(await s.gallery.list_directories())
        assert not {"media/a", "media/a/deep"} & dirs and "media/b/from_a" in dirs and "media/b/from_a/deep" in dirs
        with pytest.raises(DirectoryNotIndexedError):
            await s.gallery.directory_page("media/a")
        root_page = await s.gallery.directory_page("media")
        assert "media/a" not in [sp.page_path_rel for sp in root_page.subpages]  # the parent no longer lists it
        assert len((await s.gallery.directory_page("media/b/from_a")).vids) >= 1
        log = [ln.message for ln in await s.job_manager.logs(out["view"].job.id, limit=1000)]
        assert any(m.startswith("Source is inside a library") for m in log)

    run_services(tree, body, site_copy_source_roots=[root])


def test_move_then_rescan(tree: dict[str, Path]):
    dest = tree["root"] / "trip" / "batch"

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))

        status, out = await submit_and_run(s, MoveRequest(source=str(tree["batch"]), dest="media/trip/batch", workers=3))
        r = out["result"]
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert (r["moved"], r["deduplicated"], r["renamed"]) == (2, 1, ["conflict.mp4 -> conflict (1).mp4"])
        assert r["source_removed"] is True and len(r["warnings"]) == 1
        assert not tree["batch"].exists()  # nothing of the source folder is left
        assert (dest / "sub" / "new2.mp4").is_file() and (dest / "new1.mp4").is_file()
        assert (dest / "conflict.mp4").read_bytes() == b"different"  # the existing file is untouched
        assert (dest / "conflict (1).mp4").stat().st_size > 100  # the clashing file was kept under a new name
        assert "media/trip/batch/sub" in await s.gallery.list_directories()
        assert r["reindex"]["videos_new"] == 3  # new1, new2 and the renamed file

    run_services(tree, body)


def test_move_creates_new_folder_linked_into_parent(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        (tree["batch"] / "conflict.mp4").unlink()
        status, out = await submit_and_run(s, MoveRequest(source=str(tree["batch"]), dest="media/imported"))
        assert status is JobStatus.SUCCEEDED and out["result"]["source_removed"] is True
        assert not tree["batch"].exists()
        root_page = await s.gallery.directory_page("media")
        assert "media/imported" in [sp.page_path_rel for sp in root_page.subpages]
        root_doc = await s.browser.dirs.find_by_path(tree["root"])
        assert root_doc is not None and "imported" in root_doc.subpaths

    run_services(tree, body)


def test_move_item_file_between_gallery_folders(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        (root / "trip2" / "x.mp4").write_bytes(b"something else with a clashing name")

        status, out = await submit_and_run(s, MoveItemRequest(path="media/trip/x.mp4", dest="media/trip2"))
        r = out["result"]
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert r["outcome"] == "renamed" and r["dest"] == "media/trip2/x (1).mp4" and len(r["warnings"]) == 1
        assert not (root / "trip" / "x.mp4").exists()
        assert (root / "trip2" / "x.mp4").read_bytes() == b"something else with a clashing name"
        assert (root / "trip2" / "x (1).mp4").stat().st_size > 100
        assert [v.vid_path_rel for v in (await s.gallery.directory_page("media/trip")).vids] == []
        assert "media/trip2/x (1).mp4" in [v.vid_path_rel for v in (await s.gallery.directory_page("media/trip2")).vids]

    run_services(tree, body)


def test_move_item_with_new_name(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        status, out = await submit_and_run(s, MoveItemRequest(path="media/trip/x.mp4", dest="media/trip2", name="renamed.mp4"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["dest"] == "media/trip2/renamed.mp4"
        assert (root / "trip2" / "renamed.mp4").is_file() and not (root / "trip" / "x.mp4").exists()

        status, out = await submit_and_run(s, MoveItemRequest(path="media/trip2/renamed.mp4", dest="media/trip2", name="again.mp4"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message  # a rename in place
        assert (root / "trip2" / "again.mp4").is_file() and not (root / "trip2" / "renamed.mp4").exists()

        for bad in ("../x", "a/b", ".."):
            with pytest.raises(ValueError):
                MoveItemRequest(path="media/trip2/again.mp4", dest="media/a", name=bad)
        with pytest.raises(InvalidJobRequestError):
            await s.media_jobs.submit(MoveItemRequest(path="media/trip2/again.mp4", dest="media/trip2", name="again.mp4"))

    run_services(tree, body)


def test_move_item_merges_folder_into_its_parent(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        # The path dialog sends "<gallery>/trip" for trip/batch: dest="media", name="trip".
        status, out = await submit_and_run(s, MoveItemRequest(path="media/trip/batch", dest="media", name="trip"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert not (root / "trip" / "batch").exists()
        assert sorted(p.name for p in (root / "trip").iterdir()) == ["conflict.mp4", "dupe.mp4", "x.mp4"]
        dirs = set(await s.gallery.list_directories())
        assert "media/trip" in dirs and "media/trip/batch" not in dirs
        assert "media/trip/batch" not in [sp.page_path_rel for sp in (await s.gallery.directory_page("media/trip")).subpages]

        (root / "trip2" / "inner" / "inner").mkdir(parents=True)  # inner/inner/... would land back in inner/
        with pytest.raises(InvalidJobRequestError, match="land inside itself"):
            await s.media_jobs.submit(MoveItemRequest(path="media/trip2/inner", dest="media", name="trip2"))
        with pytest.raises(InvalidJobRequestError, match="folder named"):
            await s.media_jobs.submit(MoveItemRequest(path="media/trip2/y.mp4", dest="media", name="trip2"))

    run_services(tree, body)


def test_move_item_creates_missing_parent_folders(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        status, out = await submit_and_run(s, MoveItemRequest(path="media/trip/x.mp4", dest="media/dir_b/dir_c/dir_d"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert (root / "dir_b" / "dir_c" / "dir_d" / "x.mp4").is_file() and not (root / "trip" / "x.mp4").exists()
        assert {"media/dir_b", "media/dir_b/dir_c", "media/dir_b/dir_c/dir_d"} <= set(await s.gallery.list_directories())
        assert "media/dir_b" in [sp.page_path_rel for sp in (await s.gallery.directory_page("media")).subpages]
        assert [v.vid_path_rel for v in (await s.gallery.directory_page("media/dir_b/dir_c/dir_d")).vids] == ["media/dir_b/dir_c/dir_d/x.mp4"]

        status, out = await submit_and_run(s, MoveItemRequest(path="media/trip2", dest="media/a/new/deeper"))  # a folder
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert (root / "a" / "new" / "deeper" / "trip2" / "y.mp4").is_file() and not (root / "trip2").exists()
        assert "media/a/new" in [sp.page_path_rel for sp in (await s.gallery.directory_page("media/a")).subpages]
        assert "media/a/new/deeper/trip2" in set(await s.gallery.list_directories())

    run_services(tree, body)


def test_folder_favorites_follow_moves_and_deletes(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        for folder in ("media/trip", "media/trip/batch", "media/trip2", "media/b"):
            await s.folder_favorites.add(folder)

        status, out = await submit_and_run(s, MoveItemRequest(path="media/trip", dest="media/a/archive"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert set(await s.folder_favorites.list_all()) == {"media/a/archive/trip", "media/a/archive/trip/batch", "media/trip2", "media/b"}
        page = await s.gallery.directory_page("media/a/archive")
        assert [(sp.page_path_rel, sp.is_favorite) for sp in page.subpages] == [("media/a/archive/trip", True)]

        status, out = await submit_and_run(s, DeleteItemRequest(path="media/a/archive"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert set(await s.folder_favorites.list_all()) == {"media/trip2", "media/b"}

    run_services(tree, body)


def test_move_item_merges_folder_into_the_gallery_root(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        status, out = await submit_and_run(s, MoveItemRequest(path="media/trip2", dest="media", merge_into_dest=True))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert (root / "y.mp4").is_file() and not (root / "trip2").exists()
        assert "media/trip2" not in set(await s.gallery.list_directories())
        assert "media/y.mp4" in [v.vid_path_rel for v in (await s.gallery.directory_page("media")).vids]

        with pytest.raises(InvalidJobRequestError, match="Only a folder"):
            await s.media_jobs.submit(MoveItemRequest(path="media/y.mp4", dest="media/a", merge_into_dest=True))
        with pytest.raises(ValueError):
            MoveItemRequest(path="media/a", dest="media", name="x", merge_into_dest=True)

    run_services(tree, body)


def test_stream_sources_from_real_index(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        sources = await s.gallery.stream_sources(".")
        # b/clip2.mkv isn't browser-playable; empty/bad/conflict files have no probe entry.
        assert [i.path for i in sources.items] == ["media/a/clip1.mp4", "media/a/clip1_copy.mp4", "media/trip/batch/dupe.mp4", "media/trip/x.mp4", "media/trip2/y.mp4"]
        assert all(i.duration > 0.5 for i in sources.items)
        assert sources.total_duration == pytest.approx(sum(i.duration for i in sources.items))
        assert [i.path for i in (await s.gallery.stream_sources("media/trip")).items] == ["media/trip/batch/dupe.mp4", "media/trip/x.mp4"]

    run_services(tree, body)


def test_move_item_folder_between_gallery_folders(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))

        status, out = await submit_and_run(s, MoveItemRequest(path="media/trip", dest="media/b"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert not (root / "trip").exists() and (root / "b" / "trip" / "x.mp4").is_file()
        assert (root / "b" / "trip" / "batch" / "dupe.mp4").is_file()
        dirs = set(await s.gallery.list_directories())
        assert not {"media/trip", "media/trip/batch"} & dirs and {"media/b/trip", "media/b/trip/batch"} <= dirs
        assert "media/trip" not in [sp.page_path_rel for sp in (await s.gallery.directory_page("media")).subpages]
        assert "media/b/trip" in [sp.page_path_rel for sp in (await s.gallery.directory_page("media/b")).subpages]

    run_services(tree, body)


def test_move_item_validation(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        (tree["root"] / "trip2" / "trip").write_text("a file where the folder would go")
        bad = [
            MoveItemRequest(path="media/trip", dest="media/trip2"),  # a file with the folder's name is in the way
            MoveItemRequest(path=".", dest="media/a"),
            MoveItemRequest(path="media", dest="media/a"),  # the library itself
            MoveItemRequest(path="media/nope.mp4", dest="media/a"),
            MoveItemRequest(path="media/trip/x.mp4", dest="media/a/clip1_copy.mp4/sub"),  # a file is in the way
            MoveItemRequest(path="media/a/clip1.mp4", dest="media/a"),  # already there
            MoveItemRequest(path="media/trip", dest="media/trip/batch"),  # into itself
            MoveItemRequest(path="media/trip", dest="media/trip"),
            MoveItemRequest(path="media/trip/x.mp4", dest="../outside"),
            MoveItemRequest(path="../incoming", dest="media/a"),
        ]
        for req in bad:
            with pytest.raises(InvalidJobRequestError):
                await s.media_jobs.submit(req)
        assert (await s.media_jobs.list()).total == 0

    run_services(tree, body)


def test_delete_item_file_and_folder(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))

        status, out = await submit_and_run(s, DeleteItemRequest(path="media/a/clip1_copy.mp4"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["deleted"] == 1 and not (root / "a" / "clip1_copy.mp4").exists()
        assert "media/a/clip1_copy.mp4" not in [v.vid_path_rel for v in (await s.gallery.directory_page("media/a")).vids]

        status, out = await submit_and_run(s, DeleteItemRequest(path="media/trip"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["deleted"] == 3 and out["result"]["directories_removed"] == 2  # trip and trip/batch
        assert not (root / "trip").exists() and (root / "trip2" / "y.mp4").is_file()  # trip2 is untouched
        assert not {"media/trip", "media/trip/batch"} & set(await s.gallery.list_directories())
        assert "media/trip" not in [sp.page_path_rel for sp in (await s.gallery.directory_page("media")).subpages]

    run_services(tree, body)


def test_delete_item_validation(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        for req in [DeleteItemRequest(path="."), DeleteItemRequest(path="media"), DeleteItemRequest(path="media/nope.mp4"), DeleteItemRequest(path="../incoming")]:
            with pytest.raises(InvalidJobRequestError):
                await s.media_jobs.submit(req)
        assert (await s.media_jobs.list()).total == 0

    run_services(tree, body)


@pytest.mark.skipif(os.geteuid() == 0, reason="permission checks are meaningless as root")
def test_move_refuses_sources_it_cannot_delete_from(tree: dict[str, Path]):
    batch = tree["batch"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        batch.chmod(0o555)
        try:
            with pytest.raises(InvalidJobRequestError, match="sudo chown -R"):
                await s.media_jobs.submit(MoveRequest(source=str(batch), dest="media/imported"))
        finally:
            batch.chmod(0o755)

        (batch / "sub").chmod(0o555)
        try:
            status, out = await submit_and_run(s, MoveRequest(source=str(batch), dest="media/imported"))
        finally:
            (batch / "sub").chmod(0o755)
        job = out["view"].job
        assert status is JobStatus.FAILED and job.error_code == "permission_denied" and job.attempt_count == 1
        assert "sub" in job.error_message and "Nothing was moved" in job.error_message
        assert not (tree["root"] / "imported").exists()
        assert (batch / "new1.mp4").exists()

    run_services(tree, body)


def test_move_fails_rather_than_leave_the_source_behind(tree: dict[str, Path]):
    root, batch = tree["root"], tree["batch"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        (root / "blocked").mkdir()
        (root / "blocked" / "sub").write_text("a file where the folder 'sub' has to go")
        job = await s.media_jobs.submit(MoveRequest(source=str(batch), dest="media/blocked"))
        await s.worker.run_once()

        first = await s.media_jobs.get(job.id)
        assert first.job.status == "queued"  # failed attempt, retry scheduled: never reported as success
        assert "still exists" in first.job.error_message and "sub" in first.job.error_message
        assert first.result["source_removed"] is False and len(first.result["failed"]) == 1
        assert [p.name for p in batch.rglob("*") if p.is_file()] == ["new2.mp4"]  # everything else moved
        assert (root / "blocked" / "new1.mp4").is_file()

        (root / "blocked" / "sub").unlink()  # unblock, and make the retry due now
        await client[db]["jobs"].update_one({"_id": job.id}, {"$set": {"available_at": datetime.datetime(2000, 1, 1)}})
        await s.worker.run_once()
        done = await s.media_jobs.get(job.id)
        assert done.job.status == "succeeded" and done.job.attempt_count == 2
        assert done.result["source_removed"] is True and not batch.exists()
        assert (root / "blocked" / "sub" / "new2.mp4").is_file()

    run_services(tree, body)


def test_move_retry_succeeds_when_the_source_is_already_gone(tree: dict[str, Path]):
    root, batch = tree["root"], tree["batch"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        (root / "blocked").mkdir()
        (root / "blocked" / "sub").write_text("a file where the folder 'sub' has to go")
        job = await s.media_jobs.submit(MoveRequest(source=str(batch), dest="media/blocked"))
        await s.worker.run_once()
        assert (await s.media_jobs.get(job.id)).job.status == "queued"  # attempt 1 could not empty the source

        shutil.rmtree(batch)  # the leftovers vanish before the retry
        await client[db]["jobs"].update_one({"_id": job.id}, {"$set": {"available_at": datetime.datetime(2000, 1, 1)}})
        await s.worker.run_once()
        done = await s.media_jobs.get(job.id)
        assert done.job.status == "succeeded" and done.job.attempt_count == 2
        assert done.result["source_removed"] is True
        log = [ln.message for ln in await s.job_manager.logs(job.id, limit=1000)]
        assert any("already gone" in m for m in log)

    run_services(tree, body)


def test_move_follows_symlinked_source(tree: dict[str, Path], tmp_path: Path):
    real = tmp_path / "elsewhere" / "stash"
    real.mkdir(parents=True)
    shutil.copy(tree["root"] / "trip" / "x.mp4", real / "clip.mp4")
    inner_target = tmp_path / "linktarget"
    inner_target.mkdir()
    (inner_target / "keep.txt").write_text("not part of the move")
    (real / "inner_link").symlink_to(inner_target)  # links inside the source are moved as links, never followed
    link = tree["incoming"] / "stash_link"
    link.symlink_to(real)

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        status, out = await submit_and_run(s, MoveRequest(source=str(link), dest="media/imported_link"))
        r = out["result"]
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert (r["moved"], r["links_moved"]) == (1, 1) and r["source"] == str(link)
        assert (tree["root"] / "imported_link" / "clip.mp4").is_file()
        assert os.readlink(tree["root"] / "imported_link" / "inner_link") == str(inner_target)
        assert (inner_target / "keep.txt").read_text() == "not part of the move"
        assert not os.path.lexists(link) and not real.exists()  # the link and the folder behind it are both gone
        assert (await s.gallery.directory_page("media/imported_link")).num_vids == 1

    run_services(tree, body)


def test_submission_validation(tree: dict[str, Path], tmp_path: Path):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        bad = [
            ReindexRequest(path="../incoming"),
            ReindexRequest(path="media/does/not/exist"),
            MoveRequest(source=str(tree["root"] / "a"), dest="media/x"),
            MoveRequest(source="/etc", dest="media/x"),
            MoveRequest(source="relative/path", dest="media/x"),
            MoveRequest(source=str(tree["batch"]), dest="../outside"),
            MoveRequest(source=str(tree["incoming"] / "nope"), dest="media/x"),
        ]
        for req in bad:
            with pytest.raises(InvalidJobRequestError):
                await s.media_jobs.submit(req)
        with pytest.raises(InvalidJobRequestError, match="not the root itself"):
            await s.media_jobs.submit(MoveRequest(source=str(tree["incoming"]), dest="media/x"))
        with pytest.raises(InvalidJobRequestError, match="not the root itself"):
            await s.media_jobs.submit(MoveRequest(source=str(tree["incoming"] / "batch" / ".."), dest="media/x"))
        assert (await s.media_jobs.list()).total == 0

    run_services(tree, body)


def test_cleanup_requires_a_selection():
    with pytest.raises(ValueError):
        CleanupRequest(path=".")


def make_solid(path: Path, color: str, seconds: float, size: str, fps: int, audio: bool) -> None:
    sound = ["-f", "lavfi", "-i", f"sine=440:duration={seconds}"] if audio else []
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color={color}:s={size}:r={fps}:d={seconds}",
         *sound, "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )


def dominant_channels(video: Path) -> str:
    '''One letter (r, g or b) per frame, from the middle of the picture.'''
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(video), "-vf", "crop=8:8,scale=1:1", "-pix_fmt", "rgb24",
         "-fps_mode", "passthrough", "-f", "rawvideo", "-"],
        check=True, capture_output=True,
    ).stdout
    return "".join("rgb"[max(range(3), key=lambda c: raw[i + c])] for i in range(0, len(raw), 3))


def test_compilation_keeps_every_clip_whole_and_in_order(tree: dict[str, Path]):
    trip = tree["root"] / "trip"
    make_solid(trip / "it's red.mp4", "red", 1.0, "64x48", 10, audio=False)
    make_solid(trip / "green.mp4", "lime", 0.5, "48x96", 20, audio=True)
    make_solid(trip / "blue.mkv", "blue", 1.5, "128x96", 10, audio=True)

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        sources = ["media/trip/it's red.mp4", "media/trip/blue.mkv", "media/trip/green.mp4", "media/trip/it's red.mp4"]
        status, out = await submit_and_run(s, CompilationRequest(sources=sources, output="media/trip/made/all.mp4"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        r, made = out["result"], trip / "made" / "all.mp4"
        assert (r["clips"], r["width"], r["height"], r["fps"], r["reencoded"]) == (4, 64, 48, 20, True)
        assert dominant_channels(made) == "r" * 20 + "b" * 30 + "g" * 10 + "r" * 20
        audio = next(st for st in probe_dict(made)["streams"] if st["codec_type"] == "audio")
        assert abs(float(audio["duration"]) - 4.0) < 0.05
        assert [p.name for p in made.parent.iterdir()] == ["all.mp4"]
        assert [v.vid_path_rel for v in (await s.gallery.directory_page("media/trip/made")).vids] == ["media/trip/made/all.mp4"]

        status, out = await submit_and_run(s, CompilationRequest(
            sources=sources, output="media/trip/made/all.mp4", resolution="largest", fps=10, overwrite=True,
        ))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert [out["result"][k] for k in ("width", "height", "fps")] == [128, 96, 10]

    run_services(tree, body)


def test_compilation_of_same_format_clips_is_lossless(tree: dict[str, Path]):
    def frame_hashes(video: Path) -> list[str]:
        out = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(video), "-map", "0:v", "-f", "framemd5", "-"],
                             check=True, capture_output=True, text=True).stdout
        return [ln.split(",")[-1].strip() for ln in out.splitlines() if not ln.startswith("#")]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        sources = ["media/trip2/y.mp4", "media/a/clip1.mp4", "media/trip/x.mp4"]
        expected = [h for source in sources for h in frame_hashes(tree["root"].parent / source)]
        status, out = await submit_and_run(s, CompilationRequest(sources=sources, output="media/joined.mp4"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["reencoded"] is False
        assert frame_hashes(tree["root"] / "joined.mp4") == expected

    run_services(tree, body)


def test_compilation_refuses_to_leave_out_an_unreadable_clip(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        status, out = await submit_and_run(
            s, CompilationRequest(sources=["media/a/clip1.mp4", "media/a/bad.mp4", "media/trip/x.mp4"], output="media/a/joined.mp4")
        )
        assert status is JobStatus.FAILED and out["view"].job.error_code == "unreadable_clip"
        assert "media/a/bad.mp4" in out["view"].job.error_message
        assert not (tree["root"] / "a" / "joined.mp4").exists()

    run_services(tree, body)


def test_compilation_validation(tree: dict[str, Path]):
    pair = ["media/a/clip1.mp4", "media/trip/x.mp4"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        for sources, output, message in [
            (["media/a/clip1.mp4", "media/a/nope.mp4"], "media/o.mp4", "Video not found: media/a/nope.mp4"),
            (["media/a/clip1.mp4", "media/trip"], "media/o.mp4", "Video not found: media/trip"),
            (["media/a/clip1.mp4", "../incoming/batch/new1.mp4"], "media/o.mp4", "outside"),
            (pair, "../o.mp4", "outside"),
            (pair, "media/trip2/y.mp4", "already exists"),
            (pair, "media/a/bad.mp4/o.mp4", "not a folder"),
        ]:
            with pytest.raises(InvalidJobRequestError, match=message):
                await s.media_jobs.submit(CompilationRequest(sources=sources, output=output))
        with pytest.raises(InvalidJobRequestError, match="can't replace one of the videos"):
            await s.media_jobs.submit(CompilationRequest(sources=pair, output="media/a/../trip/x.mp4", overwrite=True))

    run_services(tree, body)
    for bad in ({"sources": pair[:1]}, {"output": "o.mkv"}, {"resolution": "custom", "width": 640}, {"width": 640, "height": 480}):
        with pytest.raises(ValueError):
            CompilationRequest(**{"sources": pair, "output": "media/o.mp4", **bad})


def test_optical_flow_job_caches_and_resumes(tree: dict[str, Path]):
    video = str(tree["root"] / "trip" / "x.mp4")  # 12 frames, so 11 frame pairs
    flow = {
        "video": video,
        "algorithm": "dis",
        "dis_preset": "ultrafast",
        "cache_flow": True,
    }

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        # Cache only: no outputs, so nothing is rendered and nothing is rescanned.
        status, out = await submit_and_run(s, OpticalFlowRequest(**flow, max_frames=5))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"] == {
            "video": video, "algorithm": "dis", "pairs": 5, "flows_cached": 0, "flows_computed": 5,
            "frames_written": 0, "cache_flow": True,
            "overlay_output": None, "particles_output": None,
        }
        assert out["view"].kind == "optical_flow" and out["view"].target == "."
        assert len(list(tree["flow_cache"].glob("x-*/*.npy"))) == 5

        # A longer request reuses the 5 cached pairs and renders both videos from the cache.
        status, out = await submit_and_run(s, OpticalFlowRequest(
            **flow, overlay_output="media/flow/overlay.mp4", particles_output="media/flow/particles.mp4",
            particle_count=200, particle_height=32,
        ))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        r = out["result"]
        assert (r["pairs"], r["flows_cached"], r["flows_computed"], r["frames_written"]) == (11, 5, 6, 11)
        assert r["reindex"]["videos_new"] == 2 and r["reindex"]["directories"] >= 1
        assert out["view"].target == "media/flow"
        for name in ("overlay.mp4", "particles.mp4"):
            assert (tree["root"] / "flow" / name).stat().st_size > 0
        assert not list((tree["root"] / "flow").glob(".*"))  # no temporary files left behind
        assert "media/flow" in await s.gallery.list_directories()
        log = [ln.message for ln in await s.job_manager.logs(out["view"].job.id, limit=1000)]
        assert any("5 cached, 6 to compute" in m for m in log) and log[-1] == "Finished"

        # Everything is cached now; an existing output is only replaced when asked.
        with pytest.raises(InvalidJobRequestError, match="already exists"):
            await s.media_jobs.submit(OpticalFlowRequest(**flow, overlay_output="media/flow/overlay.mp4"))
        status, out = await submit_and_run(s, OpticalFlowRequest(
            **flow, overlay_output="media/flow/overlay.mp4", overlay_overwrite=True,
        ))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["flows_computed"] == 0 and out["result"]["flows_cached"] == 11

        # The former all-output overwrite flag still works for saved older requests.
        status, out = await submit_and_run(s, OpticalFlowRequest(
            **flow, particles_output="media/flow/particles.mp4", overwrite=True,
        ))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message

        # The default temporary workspace recomputes flow without changing or reading the persistent cache.
        cached_files = {path for path in tree["flow_cache"].rglob("*.npy")}
        status, out = await submit_and_run(s, OpticalFlowRequest(
            video=video,
            algorithm="dis",
            dis_preset="ultrafast",
            particles_output="media/transient/particles.mp4",
            particle_count=100,
            particle_height=32,
        ))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["cache_flow"] is False
        assert (out["result"]["flows_cached"], out["result"]["flows_computed"]) == (0, 11)
        assert {path for path in tree["flow_cache"].rglob("*.npy")} == cached_files
        assert (tree["root"] / "transient" / "particles.mp4").is_file()

        # A different setting is a different cache; --recompute redoes the cached pairs.
        status, out = await submit_and_run(s, OpticalFlowRequest(**{**flow, "dis_preset": "fast"}, max_frames=2))
        assert out["result"]["flows_computed"] == 2
        status, out = await submit_and_run(s, OpticalFlowRequest(**flow, max_frames=3, recompute=True))
        assert out["result"]["flows_computed"] == 3 and out["result"]["flows_cached"] == 0

        # A cache directory chosen per job starts empty and leaves the default cache alone.
        custom = tree["flow_cache"] / "custom"
        before = len(list(tree["flow_cache"].glob("x-*/*.npy")))
        status, out = await submit_and_run(s, OpticalFlowRequest(**flow, max_frames=2, cache_dir=str(custom)))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["flows_computed"] == 2
        assert len(list(custom.glob("x-*/*.npy"))) == 2
        assert len(list(tree["flow_cache"].glob("x-*/*.npy"))) == before

    run_services(tree, body, site_flow_cache_path=tree["flow_cache"])


def test_optical_flow_submission_validation(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        inside = str(tree["root"] / "trip" / "x.mp4")
        for req in (
            OpticalFlowRequest(video="/etc/passwd"),
            OpticalFlowRequest(video="media/trip/x.mp4"),  # must be absolute
            OpticalFlowRequest(video=str(tree["root"] / "trip" / "missing.mp4")),
            OpticalFlowRequest(video=str(tree["root"] / "trip")),  # a folder
            OpticalFlowRequest(video=inside, overlay_output="../escape.mp4"),
            OpticalFlowRequest(video=inside, particles_output="media/a/clip1.mp4"),  # exists, no overwrite
            OpticalFlowRequest(video=inside, cache_dir="/tmp/elsewhere"),  # outside the allowed roots
            OpticalFlowRequest(video=inside, cache_dir="flow_cache"),  # must be absolute
            OpticalFlowRequest(video=inside, cache_dir=inside),  # a file, not a folder
        ):
            with pytest.raises(InvalidJobRequestError):
                await s.media_jobs.submit(req)
        assert (await s.media_jobs.list()).total == 0
        # Videos in a copy source root are fine to read.
        await s.media_jobs.submit(OpticalFlowRequest(video=str(tree["batch"] / "new1.mp4")))
        await s.media_jobs.submit(OpticalFlowRequest(video=inside, cache_dir=str(tree["root"] / "new" / "cache")))

    run_services(tree, body, site_flow_cache_path=tree["flow_cache"])


def test_optical_flow_request_rules():
    OpticalFlowRequest(video="/v.mp4", overlay_output="a.mp4", particles_output="b.mp4")
    for bad in (
        {"overlay_output": "clip.mkv"},
        {"overlay_output": "same.mp4", "particles_output": "./same.mp4"},
        {"particle_fade": 1.0},
        {"particle_motion": "spin"},
        {"step": 0},
        {"raft_flow_updates": 0},
        {"unknown_option": True},
    ):
        with pytest.raises(ValueError):
            OpticalFlowRequest(video="/v.mp4", **bad)


def test_transcribe_job_embeds_subtitles_without_duplicate_tracks(
    tree: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    video = str(tree["root"] / "trip" / "x.mp4")
    model = object()

    def fake_load(model_name: str) -> object:
        assert model_name == "base"
        return model

    def fake_transcribe(
        loaded_model: object,
        video_path: Path | str,
        *,
        language: str | None,
    ) -> TranscriptionResult:
        assert loaded_model is model
        assert str(video_path) == video
        return TranscriptionResult(
            language=language or "en",
            text="Whisper caption",
            segments=[
                TranscriptionSegment(
                    id=0,
                    start=0.0,
                    end=0.5,
                    text="Whisper caption",
                    tokens=[],
                    compression_ratio=1.0,
                    avg_logprob=-0.1,
                    no_speech_prob=0.1,
                    seek=0,
                    temperature=0.0,
                )
            ],
        )

    monkeypatch.setattr(
        "mediatools.ai.transcribe.load_openai_whisper_model",
        fake_load,
    )
    monkeypatch.setattr(
        "mediatools.ai.transcribe.transcribe_video_with_model",
        fake_transcribe,
    )

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        request = TranscribeRequest(video=video, model="base", embed=True)
        status, out = await submit_and_run(s, request)
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["view"].kind == "transcribe" and out["view"].target == "media/trip"
        assert {key: out["result"][key] for key in (
            "video",
            "model",
            "language",
            "segments",
            "subtitle_codec",
        )} == {
            "video": video,
            "model": "base",
            "language": "en",
            "segments": 1,
            "subtitle_codec": "mov_text",
        }
        assert "reindex" in out["result"]
        probe = await asyncio.to_thread(probe_dict, video)
        assert len([s for s in probe["streams"] if s["codec_type"] == "subtitle"]) == 1

        status, rerun = await submit_and_run(s, request)
        assert status is JobStatus.SUCCEEDED, rerun["view"].job.error_message
        probe = await asyncio.to_thread(probe_dict, video)
        assert len([s for s in probe["streams"] if s["codec_type"] == "subtitle"]) == 1

    run_services(tree, body)


def test_transcribe_directory_job_reuses_model_and_includes_subdirectories(
    tree: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    directory = tree["root"] / "trip"
    candidates = {
        str(directory / "x.mp4"),
        str(directory / "batch" / "dupe.mp4"),
        str(directory / "batch" / "conflict.mp4"),
    }
    valid = candidates - {str(directory / "batch" / "conflict.mp4")}
    model = object()
    loads = 0
    transcribed: list[str] = []

    def fake_load(model_name: str) -> object:
        nonlocal loads
        loads += 1
        return model

    def fake_transcribe(
        loaded_model: object,
        video_path: Path | str,
        *,
        language: str | None,
    ) -> TranscriptionResult:
        assert loaded_model is model
        transcribed.append(str(video_path))
        return TranscriptionResult(
            language=language or "en",
            text=Path(video_path).name,
            segments=[
                TranscriptionSegment(
                    id=0,
                    start=0.0,
                    end=0.5,
                    text=Path(video_path).name,
                    tokens=[],
                    compression_ratio=1.0,
                    avg_logprob=-0.1,
                    no_speech_prob=0.1,
                    seek=0,
                    temperature=0.0,
                )
            ],
        )

    monkeypatch.setattr(
        "mediatools.ai.transcribe.load_openai_whisper_model",
        fake_load,
    )
    monkeypatch.setattr(
        "mediatools.ai.transcribe.transcribe_video_with_model",
        fake_transcribe,
    )

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        request = TranscribeRequest(
            directory=str(directory),
            recursive=True,
            model="base",
            embed=True,
        )
        status, out = await submit_and_run(s, request)
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert loads == 1
        assert set(transcribed) == candidates
        assert out["view"].target == "media/trip"
        assert out["result"]["files"] == len(candidates)
        assert len(out["result"]["completed_files"]) == len(valid)
        assert out["result"]["skipped_files"] == ["media/trip/batch/conflict.mp4"]
        assert out["result"]["segments"] == len(valid)
        assert len(out["result"]["warnings"]) == 1
        for video in valid:
            probe = await asyncio.to_thread(probe_dict, video)
            assert len(
                [stream for stream in probe["streams"] if stream["codec_type"] == "subtitle"]
            ) == 1

    run_services(tree, body)


def test_concurrent_transcribe_jobs_share_one_model_and_alternate(
    tree: dict[str, Path], monkeypatch: pytest.MonkeyPatch,
):
    root = tree["root"]
    long, short = root / "long", root / "short"
    for i, folder in enumerate([long, long, long, long, short]):
        make_video(folder / f"{i}.mp4", 1.0 + i / 10)
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-i", str(folder / f"{i}.mp4"), "-f", "lavfi", "-i", "sine=duration=1",
             "-c:v", "copy", "-c:a", "aac", str(folder / f"{i}a.mp4")],
            check=True,
        )
        (folder / f"{i}.mp4").unlink()
    loads: list[str] = []
    order: list[str] = []
    active = 0

    def fake_transcribe(model: object, video_path: Path | str, *, language: str | None) -> TranscriptionResult:
        nonlocal active
        active += 1
        assert active == 1
        order.append(Path(video_path).parent.name)
        time.sleep(1.0)
        active -= 1
        return TranscriptionResult(language="en", text="", segments=[])

    monkeypatch.setattr("mediatools.ai.transcribe.load_openai_whisper_model", loads.append)
    monkeypatch.setattr("mediatools.ai.transcribe.transcribe_video_with_model", fake_transcribe)

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        first = await s.media_jobs.submit(TranscribeRequest(directory=str(long), model="base"))
        running = [asyncio.create_task(s.worker.run_once())]
        while not order:
            await asyncio.sleep(0.02)
        second = await s.media_jobs.submit(TranscribeRequest(directory=str(short), model="base"))
        running.append(asyncio.create_task(s.worker.run_once()))
        await asyncio.gather(*running)
        for job in (first, second):
            view = await s.media_jobs.get(job.id)
            assert view.job.status == JobStatus.SUCCEEDED, view.job.error_message
        assert loads == ["base"]
        assert sorted(order) == ["long"] * 4 + ["short"] and order[-1] == "long"

    run_services(tree, body)


def test_transcribe_folder_fails_when_the_model_cannot_load(tree: dict[str, Path], monkeypatch: pytest.MonkeyPatch):
    def fail(name: str) -> object:
        raise RuntimeError("CUDA out of memory")

    monkeypatch.setattr("mediatools.ai.transcribe.load_openai_whisper_model", fail)

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        request = TranscribeRequest(directory=str(tree["root"] / "trip"), model="base", embed=True)
        _, out = await submit_and_run(s, request)
        attempt = out["view"].attempts[-1]
        assert attempt.status == "failed" and "CUDA out of memory" in attempt.error_message
        assert not out["result"]["skipped_files"]

    run_services(tree, body)


def test_transcribe_stores_transcripts_without_changing_files(
    tree: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    folder = tree["root"] / "talks"
    folder.mkdir()
    speech, subtitled, quiet, silent = (folder / f"{n}.mp4" for n in ("speech", "subtitled", "quiet", "silent"))
    srt = tree["incoming"] / "captions.srt"
    srt.write_text("1\n00:00:00,100 --> 00:00:00,900\nAlready embedded\n")

    def make(path: Path, frequency: int, *extra: str) -> None:
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=1:size=64x48:rate=10",
             "-f", "lavfi", "-i", f"sine=frequency={frequency}:duration=1", *extra, "-pix_fmt", "yuv420p", str(path)],
            check=True,
        )

    make(speech, 300)
    make(quiet, 500)
    make(subtitled, 700, "-i", str(srt), "-map", "0", "-map", "1", "-map", "2", "-c:s", "mov_text")
    make_video(silent, 1.3)
    before = {p: p.read_bytes() for p in folder.iterdir()}
    loads: list[str] = []
    transcribed: list[str] = []

    def fake_transcribe(model: object, video_path: Path | str, *, language: str | None) -> TranscriptionResult:
        name = Path(video_path).name
        transcribed.append(name)
        segments = [] if name == "quiet.mp4" else [TranscriptionSegment(
            id=0, start=0.0, end=0.5, text=" Spoken words ", tokens=[], compression_ratio=1.0, avg_logprob=-0.1,
            no_speech_prob=0.1, seek=0, temperature=0.0,
        )]
        return TranscriptionResult(language="en", text="", segments=segments)

    monkeypatch.setattr("mediatools.ai.transcribe.load_openai_whisper_model", loads.append)
    monkeypatch.setattr("mediatools.ai.transcribe.transcribe_video_with_model", fake_transcribe)

    async def cues(s: Services, name: str) -> list[list[str]]:
        tracks = await s.gallery.indexed_subtitle_tracks(f"media/talks/{name}.mp4")
        assert tracks is not None
        return [[cue.text for cue in track.cues] for track in tracks]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        request = TranscribeRequest(directory=str(folder), model="base")
        status, out = await submit_and_run(s, request)
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert sorted(transcribed) == ["quiet.mp4", "speech.mp4"]
        assert (out["result"]["already_embedded"], out["result"]["without_audio"]) == (1, 1)
        assert out["result"]["warnings"] == []
        assert {p: p.read_bytes() for p in folder.iterdir()} == before
        assert await cues(s, "speech") == [["Spoken words"]]
        assert await cues(s, "subtitled") == [["Already embedded"]]
        assert await cues(s, "quiet") == [] and await cues(s, "silent") == []
        page = await s.gallery.directory_page("media/talks")
        assert {v.file_name for v in [*page.vids, *page.clips] if v.has_subtitles} == {"speech.mp4", "subtitled.mp4"}

        # A second run finds everything stored, even that `quiet` has no speech, and never loads Whisper.
        status, out = await submit_and_run(s, request)
        assert status is JobStatus.SUCCEEDED and out["result"]["already_transcribed"] == 2
        assert loads == ["base"] and len(transcribed) == 2

        # Re-reading embedded subtitles must not drop the stored transcript.
        await submit_and_run(s, ReindexRequest(path="media/talks", overwrite_subtitles=True))
        assert await cues(s, "speech") == [["Spoken words"]]

        # Embedding is a separate, explicit request, and applies the stored transcript.
        status, out = await submit_and_run(s, TranscribeRequest(video=str(speech), model="base", embed=True))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["subtitle_embedded"] is True and len(transcribed) == 2
        streams = (await asyncio.to_thread(probe_dict, speech))["streams"]
        assert len([st for st in streams if st["codec_type"] == "subtitle"]) == 1
        assert await cues(s, "speech") == [["Spoken words"]]

        status, out = await submit_and_run(s, TranscribeRequest(directory=str(folder), model="base", overwrite=True))
        assert status is JobStatus.SUCCEEDED
        assert sorted(transcribed[2:]) == ["quiet.mp4", "speech.mp4", "subtitled.mp4"]

    run_services(tree, body)


def test_transcribe_submission_validation(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        inside = str(tree["root"] / "trip" / "x.mp4")
        folder = tree["root"] / "trip" / "folder.mp4"
        folder.mkdir()
        for req in (
            TranscribeRequest(video=str(tree["batch"] / "new1.mp4")),
            TranscribeRequest(video=str(tree["root"] / "trip" / "missing.mp4")),
            TranscribeRequest(video=str(folder)),
        ):
            with pytest.raises(InvalidJobRequestError):
                await s.media_jobs.submit(req)
        await s.media_jobs.submit(TranscribeRequest(video=inside))
        await s.media_jobs.submit(TranscribeRequest(directory=str(tree["root"] / "trip")))

    run_services(tree, body)


def test_api_end_to_end(tree: dict[str, Path]):
    from fastapi.testclient import TestClient

    from apps.api.main import create_app
    from mediatools.client import GalleryClient

    db_name = f"test_media_api_{uuid.uuid4().hex[:8]}"
    settings = settings_for(tree, db_name)
    try:
        with TestClient(create_app(settings)) as client:
            sdk = GalleryClient(http_client=client)
            sdk.add_library(str(tree["root"]), "media", scan=False)
            sdk.update_settings(thumb_path=str(tree["thumbs"]), copy_source_roots=[str(tree["incoming"])])
            assert "text/html" in client.get("/jobs").headers["content-type"]
            assert client.get("/api/job-config").json()["copy_source_roots"] == [str(tree["incoming"].resolve())]
            bad = client.post("/api/jobs/reindex", json={"path": "../.."})
            assert bad.status_code == 422 and "outside" in bad.json()["detail"]
            assert client.post("/api/jobs/cleanup", json={"path": "."}).status_code == 422

            r = client.post("/api/jobs/reindex", json={"path": "."})
            assert r.status_code == 202
            accepted = r.json()
            assert accepted["status"] == "queued" and accepted["status_url"] == f"/v1/jobs/{accepted['job_id']}"

            deadline = time.monotonic() + 30
            while (job := client.get(accepted["status_url"]).json())["status"] in ("queued", "running"):
                assert time.monotonic() < deadline, job
                time.sleep(0.2)
            assert job["status"] == "succeeded" and job["progress_percent"] == 100
            assert "lease_token" not in job

            listing = client.get("/api/media-jobs").json()
            assert listing["total"] == 1 and listing["items"][0]["kind"] == "reindex"
            assert listing["items"][0]["result"]["directories"] == 6
            assert client.get("/v1/jobs", params={"status": "succeeded"}).json()["total"] == 1
            assert client.get("/v1/jobs/nope").status_code == 404
            log = client.get(f"/v1/jobs/{accepted['job_id']}/logs", params={"limit": 3}).json()
            assert [ln["message"] for ln in log["lines"]][-1] == "Finished" and log["last_id"] == log["lines"][-1]["id"]
            assert client.get(f"/v1/jobs/{accepted['job_id']}/logs", params={"after": log["last_id"]}).json()["lines"] == []
            assert client.get(f"/v1/jobs/{accepted['job_id']}/logs", params={"after": "bad"}).status_code == 422
            assert client.post(f"/v1/jobs/{accepted['job_id']}/cancel").json()["status"] == "succeeded"

            assert "JobsPanel.mount(" in client.get("/page/media/trip").text
    finally:
        pymongo.MongoClient(MONGO_URL).drop_database(db_name)


# --------------------------------------------------------------------------- several libraries

@pytest.fixture
def films(tree: dict[str, Path], video_cache: dict[str, Path], tmp_path: Path) -> Path:
    films = tmp_path / "films"
    (films / "old").mkdir(parents=True)
    shutil.copy(video_cache["v3"], films / "old" / "f.mp4")
    return films


def snapshot(root: Path) -> dict[str, tuple[int, int]]:
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*")}


def test_library_can_be_added_removed_and_added_back(tree: dict[str, Path], films: Path):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="media"))
        before = snapshot(films)

        added = await s.library_admin.add(LibraryAddRequest(path=str(films)))
        assert added.library.name == "films" and added.library.folders == 0 and len(added.job_ids) == 1
        assert (await s.gallery.directory_page("films")).subpages == []  # shown as empty until it is scanned
        assert [p.page_path_rel for p in (await s.gallery.directory_page(".")).subpages] == ["films", "media"]

        with pytest.raises(LibraryConflictError, match="is using"):  # its scan is still queued
            await s.library_admin.remove("films")
        assert (await s.library_admin.list()).items[0].name == "films"

        await s.worker.run_once()
        assert [v.vid_path_rel for v in (await s.gallery.directory_page("films/old")).vids] == ["films/old/f.mp4"]
        assert {lib.name: lib.videos for lib in (await s.library_admin.list()).items}["films"] == 1
        await s.folder_favorites.add("films/old")

        removed = await s.library_admin.remove("films")
        assert removed.folders_removed == 2 and snapshot(films) == before
        assert not [d for d in await s.gallery.list_directories() if d.startswith("films")]
        assert "media/trip" in await s.gallery.list_directories()
        assert await s.folder_favorites.list_all() == []
        with pytest.raises(InvalidJobRequestError, match="no library named"):
            await s.media_jobs.submit(ReindexRequest(path="films"))

        await s.library_admin.add(LibraryAddRequest(path=str(films)))
        await s.worker.run_once()
        assert await s.folder_favorites.list_all() == ["films/old"]  # favorites come back with the library

    run_services(tree, body, site_allowed_roots=[films.parent])


def test_jobs_work_across_libraries(tree: dict[str, Path], films: Path):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await s.library_admin.add(LibraryAddRequest(path=str(films), name="Old films", scan=False))
        status, out = await submit_and_run(s, ReindexRequest(path="."))
        assert status is JobStatus.SUCCEEDED and out["result"]["directories"] == 8 and out["view"].target == "."
        assert "warnings" not in out["result"]
        await s.folder_favorites.add("media/trip")

        status, out = await submit_and_run(s, MoveItemRequest(path="media/trip", dest="Old films/old"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert (films / "old" / "trip" / "x.mp4").is_file() and not (tree["root"] / "trip").exists()
        dirs = set(await s.gallery.list_directories())
        assert "Old films/old/trip/batch" in dirs and "media/trip" not in dirs
        assert await s.folder_favorites.list_all() == ["Old films/old/trip"]

        status, out = await submit_and_run(
            s, CompilationRequest(sources=["media/a/clip1.mp4", "Old films/old/f.mp4"], output="media/both.mp4"),
        )
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message

        for request in (MoveItemRequest(path="Old films", dest="media"), DeleteItemRequest(path="Old films")):
            with pytest.raises(InvalidJobRequestError, match="folder of library"):
                await s.media_jobs.submit(request)

    run_services(tree, body, site_allowed_roots=[films.parent])


def test_unavailable_library_keeps_its_index(tree: dict[str, Path], films: Path):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await s.library_admin.add(LibraryAddRequest(path=str(films), scan=False))
        await submit_and_run(s, ReindexRequest(path="."))
        films.rename(films.with_name("unplugged"))

        status, out = await submit_and_run(s, ReindexRequest(path="."))
        assert status is JobStatus.SUCCEEDED and out["result"]["directories"] == 6
        assert len(out["result"]["warnings"]) == 1 and "films was skipped" in out["result"]["warnings"][0]
        assert "films/old" in await s.gallery.list_directories()
        view = {lib.name: lib for lib in (await s.library_admin.list()).items}["films"]
        assert view.available is False and view.videos == 1
        with pytest.raises(InvalidJobRequestError, match="not available"):  # would create the folder on another disk
            await s.media_jobs.submit(MoveItemRequest(path="media/a", dest="films/new"))
        assert not films.exists()

    run_services(tree, body, site_allowed_roots=[films.parent])


def test_move_source_holding_a_library_is_refused(tree: dict[str, Path]):
    library = tree["batch"] / "sub"
    link = tree["incoming"] / "link"
    link.symlink_to(tree["batch"])

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await s.library_admin.add(LibraryAddRequest(path=str(library), scan=False))
        for source in (tree["batch"], library, link):
            with pytest.raises(InvalidJobRequestError, match="folder of library 'sub'"):
                await s.media_jobs.submit(MoveRequest(source=str(source), dest="media/x"))
        assert (library / "new2.mp4").is_file()

    run_services(tree, body)


def test_removed_library_stays_removed(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        config = ServerConfig.from_settings(settings_for(tree, db))
        assert [r.name for r in s.libraries.items] == ["media"]
        await s.library_admin.remove("media")
        restarted = await build_services(config, client[db])
        assert restarted.libraries.items == ()
        await restarted.library_admin.add(LibraryAddRequest(path=str(tree["root"]), name="Home", scan=False))

        await s.libraries.refresh()  # what every request does: changes made by another process apply
        assert [r.name for r in s.libraries.items] == ["Home"]

    run_services(tree, body)


def test_single_root_database_is_upgraded_once(tree: dict[str, Path]):
    old = datetime.datetime(2024, 1, 1, tzinfo=datetime.UTC)
    graph = {"nodes": [{"kind": "input", "id": "in", "name": "in", "sample_path": "trip/x.mp4"}], "edges": []}

    async def main() -> None:
        name = f"test_media_jobs_{uuid.uuid4().hex[:8]}"
        client: pymongo.AsyncMongoClient = pymongo.AsyncMongoClient(MONGO_URL)
        db = client[name]
        try:
            await db["favorite_folders"].insert_many([{"_id": "trip", "created_at": old}, {"_id": "media/trip", "created_at": old}])
            await db["playback_telemetry"].insert_many([
                {"_id": "1", "video_path": "trip/x.mp4", "directory_path": "trip", "received_at": old},
                {"_id": "2", "video_path": "y.mp4", "directory_path": ".", "received_at": old},
            ])
            await db["studio_graphs"].insert_one({
                "_id": "g", "name": "G", "name_key": "g", "graph": graph, "revision": 1, "created_at": old, "updated_at": old,
            })
            await db["jobs"].insert_one({
                "_id": "j", "job_type": "media.move_item.v1", "scope_id": str(tree["root"].resolve()), "status": "queued",
                "max_attempts": 3, "attempt_count": 0, "available_at": old, "created_at": old, "updated_at": old, "attempts": [],
                "cancel_requested_at": None,
            })
            await db["media_jobs"].insert_one(MediaJobRecord(
                job_id="j", job_type="media.move_item.v1", target_path=".",
                params={"path": "trip/x.mp4", "dest": ".", "name": "moved.mp4"},
            ).model_dump(by_alias=True))

            config = ServerConfig.from_settings(settings_for(tree, name))
            services = await build_services(config, db)
            assert services.libraries.items == ()
            await services.library_admin.add(LibraryAddRequest(path=str(tree["root"]), name="media", scan=False))
            services = await build_services(config, db)

            # A folder that already had the library's name is still told apart from an upgraded path.
            assert set(await services.folder_favorites.list_all()) == {"media/trip", "media/media/trip"}
            telemetry = {d["_id"]: (d["video_path"], d["directory_path"]) async for d in db["playback_telemetry"].find()}
            assert telemetry == {"1": ("media/trip/x.mp4", "media/trip"), "2": ("media/y.mp4", "media")}
            saved = await services.studio.get_graph("g")
            assert saved.graph.nodes[0].sample_path == "media/trip/x.mp4"  # type: ignore[union-attr]

            await services.worker.run_once()  # the job queued before the upgrade still runs
            view = await services.media_jobs.get("j")
            assert view.job.status == "succeeded" and view.target == "media", view.job.error_message
            assert (tree["root"] / "moved.mp4").is_file()
        finally:
            await client.drop_database(name)
            await client.aclose()

    asyncio.run(main())


def test_library_http_api(tree: dict[str, Path], films: Path):
    from fastapi.testclient import TestClient

    from apps.api.main import create_app
    from mediatools.client import GalleryClient, GalleryClientError

    db_name = f"test_media_api_{uuid.uuid4().hex[:8]}"
    app = create_app(settings_for(tree, db_name, site_run_worker=False, site_allowed_roots=[films, tree["root"]]))
    try:
        with TestClient(app) as client:
            assert "text/html" in client.get("/libraries?add=1").headers["content-type"]
            sdk = GalleryClient(http_client=client)
            sdk.add_library(str(tree["root"]), "media", scan=False)
            assert [lib.name for lib in sdk.list_libraries()] == ["media"]
            for bad, status in [
                ({"path": "/etc"}, 422), ({"path": str(films / "nope")}, 422), ({"path": str(films), "name": "a/b"}, 422),
                ({"path": str(tree["root"] / "trip")}, 409), ({"path": str(films), "name": "MEDIA"}, 409),
            ]:
                assert client.post("/api/libraries", json=bad).status_code == status, bad
            assert sdk.add_library(str(films), "Old films", scan=False).job_ids == []
            assert client.get("/disk/Old%20films/old/f.mp4").status_code == 200
            assert client.get("/video/Old%20films/old/f.mp4").status_code == 404  # in the gallery once it was scanned
            assert sdk.remove_library("Old films").path == str(films)
            assert client.get("/disk/Old%20films/old/f.mp4").status_code == 404 and (films / "old" / "f.mp4").is_file()
            with pytest.raises(GalleryClientError, match="no library named"):
                sdk.remove_library("Old films")
    finally:
        with pymongo.MongoClient(MONGO_URL) as mongo:
            mongo.drop_database(db_name)


# ---------------------------------------------------------------------------
# Settings stored in the database
# ---------------------------------------------------------------------------

def test_new_database_starts_unconfigured(tree: dict[str, Path]):
    async def main() -> None:
        name = f"test_media_jobs_{uuid.uuid4().hex[:8]}"
        client: pymongo.AsyncMongoClient = pymongo.AsyncMongoClient(MONGO_URL)
        try:
            services = await build_services(ServerConfig.from_settings(settings_for(tree, name)), client[name])
            assert services.libraries.items == ()
            assert services.settings.copy_source_roots == ()
            assert services.settings.values == services.settings.values.__class__()
        finally:
            await client.drop_database(name)
            await client.aclose()

    asyncio.run(main())


def test_changed_settings_apply_without_a_restart(tree: dict[str, Path], tmp_path: Path):
    async def body(web: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        # A separate worker process, started before the settings change.
        worker = await build_services(ServerConfig.from_settings(settings_for(tree, db)), client[db])
        thumbs = tmp_path / "other_thumbs"
        await web.settings_admin.update(SettingsUpdate(thumb_path=str(thumbs), copy_source_roots=None))
        job = await web.media_jobs.submit(ThumbnailsRequest(path="media/trip"))
        await worker.worker.run_once()
        assert (await web.media_jobs.get(job.id)).job.status == "succeeded"
        assert len(list(thumbs.glob("*.gif"))) == 2 and not list(tree["thumbs"].glob("*.gif"))
        file_hash = index_hash_func(tree["root"] / "trip" / "x.mp4")
        assert web.gallery.thumbnail_file(file_hash).parent == thumbs
        with pytest.raises(InvalidJobRequestError, match="no folders to move from"):
            await web.media_jobs.submit(MoveRequest(source=str(tree["batch"]), dest="media/x"))

        await web.settings_admin.update(SettingsUpdate(worker_concurrency=3, job_lease_seconds=20))
        stop = asyncio.Event()
        running = asyncio.create_task(worker.worker.run(stop))
        await asyncio.sleep(0.5)
        stop.set()
        await running
        assert (worker.worker.concurrency, worker.worker.lease_seconds) == (3, 20)

        # A missing folder may be an unplugged drive, so it isn't created again.
        shutil.rmtree(thumbs)
        status, out = await submit_and_run(web, ThumbnailsRequest(path="media/trip"))
        assert status is JobStatus.FAILED and out["view"].job.error_code == "thumbnails_unavailable" and not thumbs.exists()

    run_services(tree, body)


def test_settings_and_database_http_api(tree: dict[str, Path]):
    from fastapi.testclient import TestClient

    from apps.api.main import create_app
    from mediatools.client import GalleryClient

    db_name = f"test_media_api_{uuid.uuid4().hex[:8]}"
    app = create_app(settings_for(tree, db_name, site_run_worker=False))
    try:
        with TestClient(app) as client:
            assert "text/html" in client.get("/settings").headers["content-type"]
            admin = client.get("/admin").text
            assert 'class="admin-sidebar"' in admin
            for section in ("browse", "upload", "telemetry"):
                assert f'data-tab="{section}"' in admin
                assert 'embed=admin' in admin
            assert 'data-tab="job-queue"' not in admin
            assert 'data-frame="/jobs?embed=admin"' not in admin
            assert 'href="/jobs"' in admin
            old_libraries = client.get("/libraries?add=1", follow_redirects=False)
            assert old_libraries.headers["location"] == "/admin?add=1#libraries"
            sdk = GalleryClient(http_client=client)
            sdk.add_library(str(tree["root"]), "media", scan=False)
            assert sdk.update_settings(max_clip_duration=12, gemini_api_key="top-secret").values.max_clip_duration == 12
            assert sdk.get_settings().gemini_api_key_source == "settings"
            assert client.get("/api/studio/ai/status").json()["enabled"] is True
            for bad in ({"max_clip_duration": -1}, {"worker_concurrency": 0}, {"thumb_width": 0}, {"thumb_fps": 2.5}, {"unknown": 1}, {"thumb_path": "/nope/nope"}):
                assert client.patch("/api/settings", json=bad).status_code == 422, bad
            assert client.patch("/api/settings", json={"copy_source_roots": []}).status_code == 200
            assert client.get("/api/job-config").json()["copy_source_roots"] == []

            overview = client.get("/api/database").json()
            assert overview["name"] == db_name and overview["servers"] == [MONGO_URL.removeprefix("mongodb://")]
            counts = {c["name"]: c["documents"] for c in overview["collections"]}
            assert counts["libraries"] == counts["site_settings"] == 1
            page = client.get("/api/database/site_settings").json()
            assert page["documents"][0]["gemini_api_key"] == "(hidden)" and "top-secret" not in str(page)
            assert client.get("/api/database/libraries", params={"prefix": "me"}).json()["total"] == 1
            assert client.get("/api/database/libraries", params={"prefix": str(tree["root"])}).json()["total"] == 1
            assert client.get("/api/database/libraries", params={"prefix": ".*"}).json()["total"] == 0
            assert client.get("/api/database/nope").status_code == 404
    finally:
        with pymongo.MongoClient(MONGO_URL) as mongo:
            mongo.drop_database(db_name)
