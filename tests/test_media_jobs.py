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
from mediatools.application import DirectoryNotIndexedError, InvalidJobRequestError
from mediatools.contracts import (
    CleanupRequest,
    CompilationRequest,
    ConvertMp4Request,
    DeleteItemRequest,
    MoveItemRequest,
    MoveRequest,
    OpticalFlowRequest,
    ReindexRequest,
    SubtitleCue,
    SubtitleTrack,
    ThumbnailsRequest,
    TranscribeRequest,
)
from mediatools.index_db import index_hash_func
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
    return Settings(
        site_root_path=tree["root"], site_thumb_path=tree["thumbs"], site_mongodb_url=MONGO_URL,
        site_database_name=db_name, **{"site_copy_source_roots": [tree["incoming"]], **extra},
    )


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
            await body(await build_services(config, client[db_name]), client, db_name)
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
        assert set(await s.gallery.list_directories()) == {".", "a", "b", "trip", "trip/batch", "trip2"}
        log = [ln.message for ln in await s.job_manager.logs(out["view"].job.id, limit=1000)]
        assert any(m.startswith("Found 6 directories") for m in log)
        assert "[1/6] .: 0 videos, 0 images" in log
        assert sum(m.startswith("[") and "/6] " in m for m in log) == 6
        assert any("unreadable: a/bad.mp4" in m for m in log)
        assert log[-1] == "Finished"

        def disk_size(p: Path) -> int:
            return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())

        ftree = await s.browser.tree()
        by_path = {f.path: f for f in ftree.folders}
        assert ftree.total_size == disk_size(tree["root"]) == by_path["."].size
        assert by_path["trip"].size == disk_size(tree["root"] / "trip")
        assert by_path["trip/batch"].parent == "trip" and by_path["trip"].num_subdirs == 1
        assert round(by_path["a"].percent, 6) == round(100 * disk_size(tree["root"] / "a") / ftree.total_size, 6)
        assert (by_path["a"].num_videos, by_path["a"].files) == (4, 4)
        listing = await s.browser.files("trip/batch")
        assert [(f.name, f.size) for f in listing.files] == [
            ("conflict.mp4", 9), ("dupe.mp4", (tree["root"] / "trip/batch/dupe.mp4").stat().st_size),
        ]

        shutil.rmtree(tree["root"] / "trip" / "batch")
        status, out = await submit_and_run(s, ReindexRequest(path="trip"))
        assert status is JobStatus.SUCCEEDED and out["result"]["directories_removed"] == 1
        assert set(await s.gallery.list_directories()) == {".", "a", "b", "trip", "trip2"}  # trip2 untouched
        page = await s.gallery.directory_page("trip")
        assert [v.vid_path_rel for v in page.vids] == ["trip/x.mp4"]

    run_services(tree, body)


def test_reindex_can_store_subtitles_in_video_index(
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
            ReindexRequest(path=".", extract_subtitles=True, subtitle_workers=2),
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

        indexed = await s.gallery.indexed_subtitle_tracks("trip/x.mp4")
        assert indexed == [track]

        status, out = await submit_and_run(
            s, ReindexRequest(path=".", extract_subtitles=True)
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
            s, ReindexRequest(path=".", extract_subtitles=True)
        )
        assert status is JobStatus.SUCCEEDED
        assert out["result"]["subtitles"]["extracted"] == 5
        assert out["result"]["subtitles"]["skipped_existing"] == 0

    run_services(tree, body)


def test_overlapping_jobs_wait_disjoint_jobs_run_in_parallel(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        jobs = [
            await s.media_jobs.submit(ReindexRequest(path=".")),
            await s.media_jobs.submit(ReindexRequest(path="trip")),
            await s.media_jobs.submit(ThumbnailsRequest(path="a")),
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
        status, out = await submit_and_run(s, ThumbnailsRequest(path="trip", workers=2))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["created"] == 2 and out["result"]["error_count"] == 1  # batch/conflict.mp4 isn't a video
        gif = tree["thumbs"] / f"{index_hash_func(tree['root'] / 'trip' / 'x.mp4')}.gif"
        assert gif.stat().st_size > 0
        assert not list(tree["thumbs"].glob(".*tmp*"))
        status, out = await submit_and_run(s, ThumbnailsRequest(path="trip"))
        assert out["result"]["created"] == 0 and out["result"]["skipped_existing"] == 2

    run_services(tree, body)


def test_cleanup_dry_run_then_delete(tree: dict[str, Path]):
    a = tree["root"] / "a"

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        req = {"path": "a", "delete_empty": True, "delete_unprobable": True, "delete_duplicates": True}
        status, out = await submit_and_run(s, CleanupRequest(**req))
        r = out["result"]
        assert status is JobStatus.SUCCEEDED and r["dry_run"] is True and r["deleted"] == 0
        assert r["counts"] == {"empty": 1, "unprobable": 1, "duplicates": 1}
        assert r["duplicates"] == ["a/clip1.mp4 (kept clip1_copy.mp4)"]
        assert len(list(a.iterdir())) == 4

        status, out = await submit_and_run(s, CleanupRequest(**req, dry_run=False))
        assert status is JobStatus.SUCCEEDED and out["result"]["deleted"] == 3
        assert [p.name for p in a.iterdir()] == ["clip1_copy.mp4"]
        assert out["result"]["reindex"]["videos"] == 1

    run_services(tree, body)


def test_convert_mp4(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        status, out = await submit_and_run(s, ConvertMp4Request(path="b"))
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
        assert {"a", "a/deep"} <= set(await s.gallery.list_directories())
        assert len((await s.gallery.directory_page("a")).vids) >= 1

        status, out = await submit_and_run(s, MoveRequest(source=str(src), dest="b/from_a"))
        r = out["result"]
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert r["source_removed"] is True and not src.exists()
        assert r["source_reindex"]["directories_removed"] == 2  # a and a/deep

        dirs = set(await s.gallery.list_directories())
        assert not {"a", "a/deep"} & dirs and "b/from_a" in dirs and "b/from_a/deep" in dirs
        with pytest.raises(DirectoryNotIndexedError):
            await s.gallery.directory_page("a")
        root_page = await s.gallery.directory_page(".")
        assert "a" not in [sp.page_path_rel for sp in root_page.subpages]  # the parent no longer lists it
        assert len((await s.gallery.directory_page("b/from_a")).vids) >= 1
        log = [ln.message for ln in await s.job_manager.logs(out["view"].job.id, limit=1000)]
        assert any(m.startswith("Source is inside the gallery") for m in log)

    run_services(tree, body, site_copy_source_roots=[root])


def test_move_then_rescan(tree: dict[str, Path]):
    dest = tree["root"] / "trip" / "batch"

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))

        status, out = await submit_and_run(s, MoveRequest(source=str(tree["batch"]), dest="trip/batch", workers=3))
        r = out["result"]
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert (r["moved"], r["deduplicated"], r["renamed"]) == (2, 1, ["conflict.mp4 -> conflict (1).mp4"])
        assert r["source_removed"] is True and len(r["warnings"]) == 1
        assert not tree["batch"].exists()  # nothing of the source folder is left
        assert (dest / "sub" / "new2.mp4").is_file() and (dest / "new1.mp4").is_file()
        assert (dest / "conflict.mp4").read_bytes() == b"different"  # the existing file is untouched
        assert (dest / "conflict (1).mp4").stat().st_size > 100  # the clashing file was kept under a new name
        assert "trip/batch/sub" in await s.gallery.list_directories()
        assert r["reindex"]["videos_new"] == 3  # new1, new2 and the renamed file

    run_services(tree, body)


def test_move_creates_new_folder_linked_into_parent(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        (tree["batch"] / "conflict.mp4").unlink()
        status, out = await submit_and_run(s, MoveRequest(source=str(tree["batch"]), dest="imported"))
        assert status is JobStatus.SUCCEEDED and out["result"]["source_removed"] is True
        assert not tree["batch"].exists()
        root_page = await s.gallery.directory_page(".")
        assert "imported" in [sp.page_path_rel for sp in root_page.subpages]
        root_doc = await s.gallery.dirs.find_by_path(tree["root"])
        assert root_doc is not None and "imported" in root_doc.subpaths

    run_services(tree, body)


def test_move_item_file_between_gallery_folders(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        (root / "trip2" / "x.mp4").write_bytes(b"something else with a clashing name")

        status, out = await submit_and_run(s, MoveItemRequest(path="trip/x.mp4", dest="trip2"))
        r = out["result"]
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert r["outcome"] == "renamed" and r["dest"] == "trip2/x (1).mp4" and len(r["warnings"]) == 1
        assert not (root / "trip" / "x.mp4").exists()
        assert (root / "trip2" / "x.mp4").read_bytes() == b"something else with a clashing name"
        assert (root / "trip2" / "x (1).mp4").stat().st_size > 100
        assert [v.vid_path_rel for v in (await s.gallery.directory_page("trip")).vids] == []
        assert "trip2/x (1).mp4" in [v.vid_path_rel for v in (await s.gallery.directory_page("trip2")).vids]

    run_services(tree, body)


def test_move_item_with_new_name(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        status, out = await submit_and_run(s, MoveItemRequest(path="trip/x.mp4", dest="trip2", name="renamed.mp4"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["dest"] == "trip2/renamed.mp4"
        assert (root / "trip2" / "renamed.mp4").is_file() and not (root / "trip" / "x.mp4").exists()

        status, out = await submit_and_run(s, MoveItemRequest(path="trip2/renamed.mp4", dest="trip2", name="again.mp4"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message  # a rename in place
        assert (root / "trip2" / "again.mp4").is_file() and not (root / "trip2" / "renamed.mp4").exists()

        for bad in ("../x", "a/b", ".."):
            with pytest.raises(ValueError):
                MoveItemRequest(path="trip2/again.mp4", dest="a", name=bad)
        with pytest.raises(InvalidJobRequestError):
            await s.media_jobs.submit(MoveItemRequest(path="trip2/again.mp4", dest="trip2", name="again.mp4"))

    run_services(tree, body)


def test_move_item_merges_folder_into_its_parent(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        # The path dialog sends "<gallery>/trip" for trip/batch: dest=".", name="trip".
        status, out = await submit_and_run(s, MoveItemRequest(path="trip/batch", dest=".", name="trip"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert not (root / "trip" / "batch").exists()
        assert sorted(p.name for p in (root / "trip").iterdir()) == ["conflict.mp4", "dupe.mp4", "x.mp4"]
        dirs = set(await s.gallery.list_directories())
        assert "trip" in dirs and "trip/batch" not in dirs
        assert "trip/batch" not in [sp.page_path_rel for sp in (await s.gallery.directory_page("trip")).subpages]

        (root / "trip2" / "inner" / "inner").mkdir(parents=True)  # inner/inner/... would land back in inner/
        with pytest.raises(InvalidJobRequestError, match="land inside itself"):
            await s.media_jobs.submit(MoveItemRequest(path="trip2/inner", dest=".", name="trip2"))
        with pytest.raises(InvalidJobRequestError, match="folder named"):
            await s.media_jobs.submit(MoveItemRequest(path="trip2/y.mp4", dest=".", name="trip2"))

    run_services(tree, body)


def test_move_item_creates_missing_parent_folders(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        status, out = await submit_and_run(s, MoveItemRequest(path="trip/x.mp4", dest="dir_b/dir_c/dir_d"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert (root / "dir_b" / "dir_c" / "dir_d" / "x.mp4").is_file() and not (root / "trip" / "x.mp4").exists()
        assert {"dir_b", "dir_b/dir_c", "dir_b/dir_c/dir_d"} <= set(await s.gallery.list_directories())
        assert "dir_b" in [sp.page_path_rel for sp in (await s.gallery.directory_page(".")).subpages]
        assert [v.vid_path_rel for v in (await s.gallery.directory_page("dir_b/dir_c/dir_d")).vids] == ["dir_b/dir_c/dir_d/x.mp4"]

        status, out = await submit_and_run(s, MoveItemRequest(path="trip2", dest="a/new/deeper"))  # a folder
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert (root / "a" / "new" / "deeper" / "trip2" / "y.mp4").is_file() and not (root / "trip2").exists()
        assert "a/new" in [sp.page_path_rel for sp in (await s.gallery.directory_page("a")).subpages]
        assert "a/new/deeper/trip2" in set(await s.gallery.list_directories())

    run_services(tree, body)


def test_folder_favorites_follow_moves_and_deletes(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        for folder in ("trip", "trip/batch", "trip2", "b"):
            await s.folder_favorites.add(folder)

        status, out = await submit_and_run(s, MoveItemRequest(path="trip", dest="a/archive"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert set(await s.folder_favorites.list_all()) == {"a/archive/trip", "a/archive/trip/batch", "trip2", "b"}
        page = await s.gallery.directory_page("a/archive")
        assert [(sp.page_path_rel, sp.is_favorite) for sp in page.subpages] == [("a/archive/trip", True)]

        status, out = await submit_and_run(s, DeleteItemRequest(path="a/archive"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert set(await s.folder_favorites.list_all()) == {"trip2", "b"}

    run_services(tree, body)


def test_move_item_merges_folder_into_the_gallery_root(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        status, out = await submit_and_run(s, MoveItemRequest(path="trip2", dest=".", merge_into_dest=True))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert (root / "y.mp4").is_file() and not (root / "trip2").exists()
        assert "trip2" not in set(await s.gallery.list_directories())
        assert "y.mp4" in [v.vid_path_rel for v in (await s.gallery.directory_page(".")).vids]

        with pytest.raises(InvalidJobRequestError, match="Only a folder"):
            await s.media_jobs.submit(MoveItemRequest(path="y.mp4", dest="a", merge_into_dest=True))
        with pytest.raises(ValueError):
            MoveItemRequest(path="a", dest=".", name="x", merge_into_dest=True)

    run_services(tree, body)


def test_stream_sources_from_real_index(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))
        sources = await s.gallery.stream_sources(".")
        # b/clip2.mkv isn't browser-playable; empty/bad/conflict files have no probe entry.
        assert [i.path for i in sources.items] == ["a/clip1.mp4", "a/clip1_copy.mp4", "trip/batch/dupe.mp4", "trip/x.mp4", "trip2/y.mp4"]
        assert all(i.duration > 0.5 for i in sources.items)
        assert sources.total_duration == pytest.approx(sum(i.duration for i in sources.items))
        assert [i.path for i in (await s.gallery.stream_sources("trip")).items] == ["trip/batch/dupe.mp4", "trip/x.mp4"]

    run_services(tree, body)


def test_move_item_folder_between_gallery_folders(tree: dict[str, Path]):
    root = tree["root"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        await submit_and_run(s, ReindexRequest(path="."))

        status, out = await submit_and_run(s, MoveItemRequest(path="trip", dest="b"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert not (root / "trip").exists() and (root / "b" / "trip" / "x.mp4").is_file()
        assert (root / "b" / "trip" / "batch" / "dupe.mp4").is_file()
        dirs = set(await s.gallery.list_directories())
        assert not {"trip", "trip/batch"} & dirs and {"b/trip", "b/trip/batch"} <= dirs
        assert "trip" not in [sp.page_path_rel for sp in (await s.gallery.directory_page(".")).subpages]
        assert "b/trip" in [sp.page_path_rel for sp in (await s.gallery.directory_page("b")).subpages]

    run_services(tree, body)


def test_move_item_validation(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        (tree["root"] / "trip2" / "trip").write_text("a file where the folder would go")
        bad = [
            MoveItemRequest(path="trip", dest="trip2"),  # a file with the folder's name is in the way
            MoveItemRequest(path=".", dest="a"),
            MoveItemRequest(path="nope.mp4", dest="a"),
            MoveItemRequest(path="trip/x.mp4", dest="a/clip1_copy.mp4/sub"),  # a file is in the way
            MoveItemRequest(path="a/clip1.mp4", dest="a"),  # already there
            MoveItemRequest(path="trip", dest="trip/batch"),  # into itself
            MoveItemRequest(path="trip", dest="trip"),
            MoveItemRequest(path="trip/x.mp4", dest="../outside"),
            MoveItemRequest(path="../incoming", dest="a"),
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

        status, out = await submit_and_run(s, DeleteItemRequest(path="a/clip1_copy.mp4"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["deleted"] == 1 and not (root / "a" / "clip1_copy.mp4").exists()
        assert "a/clip1_copy.mp4" not in [v.vid_path_rel for v in (await s.gallery.directory_page("a")).vids]

        status, out = await submit_and_run(s, DeleteItemRequest(path="trip"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["deleted"] == 3 and out["result"]["directories_removed"] == 2  # trip and trip/batch
        assert not (root / "trip").exists() and (root / "trip2" / "y.mp4").is_file()  # trip2 is untouched
        assert not {"trip", "trip/batch"} & set(await s.gallery.list_directories())
        assert "trip" not in [sp.page_path_rel for sp in (await s.gallery.directory_page(".")).subpages]

    run_services(tree, body)


def test_delete_item_validation(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        for req in [DeleteItemRequest(path="."), DeleteItemRequest(path="nope.mp4"), DeleteItemRequest(path="../incoming")]:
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
                await s.media_jobs.submit(MoveRequest(source=str(batch), dest="imported"))
        finally:
            batch.chmod(0o755)

        (batch / "sub").chmod(0o555)
        try:
            status, out = await submit_and_run(s, MoveRequest(source=str(batch), dest="imported"))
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
        job = await s.media_jobs.submit(MoveRequest(source=str(batch), dest="blocked"))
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
        job = await s.media_jobs.submit(MoveRequest(source=str(batch), dest="blocked"))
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
        status, out = await submit_and_run(s, MoveRequest(source=str(link), dest="imported_link"))
        r = out["result"]
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert (r["moved"], r["links_moved"]) == (1, 1) and r["source"] == str(link)
        assert (tree["root"] / "imported_link" / "clip.mp4").is_file()
        assert os.readlink(tree["root"] / "imported_link" / "inner_link") == str(inner_target)
        assert (inner_target / "keep.txt").read_text() == "not part of the move"
        assert not os.path.lexists(link) and not real.exists()  # the link and the folder behind it are both gone
        assert (await s.gallery.directory_page("imported_link")).num_vids == 1

    run_services(tree, body)


def test_submission_validation(tree: dict[str, Path], tmp_path: Path):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        bad = [
            ReindexRequest(path="../incoming"),
            ReindexRequest(path="does/not/exist"),
            MoveRequest(source=str(tree["root"] / "a"), dest="x"),
            MoveRequest(source="/etc", dest="x"),
            MoveRequest(source="relative/path", dest="x"),
            MoveRequest(source=str(tree["batch"]), dest="../outside"),
            MoveRequest(source=str(tree["incoming"] / "nope"), dest="x"),
        ]
        for req in bad:
            with pytest.raises(InvalidJobRequestError):
                await s.media_jobs.submit(req)
        with pytest.raises(InvalidJobRequestError, match="not the root itself"):
            await s.media_jobs.submit(MoveRequest(source=str(tree["incoming"]), dest="x"))
        with pytest.raises(InvalidJobRequestError, match="not the root itself"):
            await s.media_jobs.submit(MoveRequest(source=str(tree["incoming"] / "batch" / ".."), dest="x"))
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
        sources = ["trip/it's red.mp4", "trip/blue.mkv", "trip/green.mp4", "trip/it's red.mp4"]
        status, out = await submit_and_run(s, CompilationRequest(sources=sources, output="trip/made/all.mp4"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        r, made = out["result"], trip / "made" / "all.mp4"
        assert (r["clips"], r["width"], r["height"], r["fps"], r["reencoded"]) == (4, 64, 48, 20, True)
        assert dominant_channels(made) == "r" * 20 + "b" * 30 + "g" * 10 + "r" * 20
        audio = next(st for st in probe_dict(made)["streams"] if st["codec_type"] == "audio")
        assert abs(float(audio["duration"]) - 4.0) < 0.05
        assert [p.name for p in made.parent.iterdir()] == ["all.mp4"]
        assert [v.vid_path_rel for v in (await s.gallery.directory_page("trip/made")).vids] == ["trip/made/all.mp4"]

        status, out = await submit_and_run(s, CompilationRequest(
            sources=sources, output="trip/made/all.mp4", resolution="largest", fps=10, overwrite=True,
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
        sources = ["trip2/y.mp4", "a/clip1.mp4", "trip/x.mp4"]
        expected = [h for source in sources for h in frame_hashes(tree["root"] / source)]
        status, out = await submit_and_run(s, CompilationRequest(sources=sources, output="joined.mp4"))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["reencoded"] is False
        assert frame_hashes(tree["root"] / "joined.mp4") == expected

    run_services(tree, body)


def test_compilation_refuses_to_leave_out_an_unreadable_clip(tree: dict[str, Path]):
    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        status, out = await submit_and_run(
            s, CompilationRequest(sources=["a/clip1.mp4", "a/bad.mp4", "trip/x.mp4"], output="a/joined.mp4")
        )
        assert status is JobStatus.FAILED and out["view"].job.error_code == "unreadable_clip"
        assert "a/bad.mp4" in out["view"].job.error_message
        assert not (tree["root"] / "a" / "joined.mp4").exists()

    run_services(tree, body)


def test_compilation_validation(tree: dict[str, Path]):
    pair = ["a/clip1.mp4", "trip/x.mp4"]

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        for sources, output, message in [
            (["a/clip1.mp4", "a/nope.mp4"], "o.mp4", "Video not found: a/nope.mp4"),
            (["a/clip1.mp4", "trip"], "o.mp4", "Video not found: trip"),
            (["a/clip1.mp4", "../incoming/batch/new1.mp4"], "o.mp4", "outside"),
            (pair, "../o.mp4", "outside"),
            (pair, "trip2/y.mp4", "already exists"),
            (pair, "a/bad.mp4/o.mp4", "not a folder"),
        ]:
            with pytest.raises(InvalidJobRequestError, match=message):
                await s.media_jobs.submit(CompilationRequest(sources=sources, output=output))
        with pytest.raises(InvalidJobRequestError, match="can't replace one of the videos"):
            await s.media_jobs.submit(CompilationRequest(sources=pair, output="a/../trip/x.mp4", overwrite=True))

    run_services(tree, body)
    for bad in ({"sources": pair[:1]}, {"output": "o.mkv"}, {"resolution": "custom", "width": 640}, {"width": 640, "height": 480}):
        with pytest.raises(ValueError):
            CompilationRequest(**{"sources": pair, "output": "o.mp4", **bad})


def test_optical_flow_job_caches_and_resumes(tree: dict[str, Path]):
    video = str(tree["root"] / "trip" / "x.mp4")  # 12 frames, so 11 frame pairs
    flow = {"video": video, "algorithm": "dis", "dis_preset": "ultrafast"}

    async def body(s: Services, client: pymongo.AsyncMongoClient, db: str) -> None:
        # Cache only: no outputs, so nothing is rendered and nothing is rescanned.
        status, out = await submit_and_run(s, OpticalFlowRequest(**flow, max_frames=5))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"] == {
            "video": video, "algorithm": "dis", "pairs": 5, "flows_cached": 0, "flows_computed": 5,
            "frames_written": 0, "overlay_output": None, "particles_output": None,
        }
        assert out["view"].kind == "optical_flow" and out["view"].target == "."
        assert len(list(tree["flow_cache"].glob("x-*/*.npy"))) == 5

        # A longer request reuses the 5 cached pairs and renders both videos from the cache.
        status, out = await submit_and_run(s, OpticalFlowRequest(
            **flow, overlay_output="flow/overlay.mp4", particles_output="flow/particles.mp4",
            particle_count=200, particle_height=32,
        ))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        r = out["result"]
        assert (r["pairs"], r["flows_cached"], r["flows_computed"], r["frames_written"]) == (11, 5, 6, 11)
        assert r["reindex"]["videos_new"] == 2 and r["reindex"]["directories"] >= 1
        assert out["view"].target == "flow"
        for name in ("overlay.mp4", "particles.mp4"):
            assert (tree["root"] / "flow" / name).stat().st_size > 0
        assert not list((tree["root"] / "flow").glob(".*"))  # no temporary files left behind
        assert "flow" in await s.gallery.list_directories()
        log = [ln.message for ln in await s.job_manager.logs(out["view"].job.id, limit=1000)]
        assert any("5 cached, 6 to compute" in m for m in log) and log[-1] == "Finished"

        # Everything is cached now; an existing output is only replaced when asked.
        with pytest.raises(InvalidJobRequestError, match="already exists"):
            await s.media_jobs.submit(OpticalFlowRequest(**flow, overlay_output="flow/overlay.mp4"))
        status, out = await submit_and_run(s, OpticalFlowRequest(
            **flow, overlay_output="flow/overlay.mp4", overlay_overwrite=True,
        ))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["result"]["flows_computed"] == 0 and out["result"]["flows_cached"] == 11

        # The former all-output overwrite flag still works for saved older requests.
        status, out = await submit_and_run(s, OpticalFlowRequest(
            **flow, particles_output="flow/particles.mp4", overwrite=True,
        ))
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message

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
            OpticalFlowRequest(video="trip/x.mp4"),  # must be absolute
            OpticalFlowRequest(video=str(tree["root"] / "trip" / "missing.mp4")),
            OpticalFlowRequest(video=str(tree["root"] / "trip")),  # a folder
            OpticalFlowRequest(video=inside, overlay_output="../escape.mp4"),
            OpticalFlowRequest(video=inside, particles_output="a/clip1.mp4"),  # exists, no overwrite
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
        request = TranscribeRequest(video=video, model="base")
        status, out = await submit_and_run(s, request)
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert out["view"].kind == "transcribe" and out["view"].target == "trip"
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
        )
        status, out = await submit_and_run(s, request)
        assert status is JobStatus.SUCCEEDED, out["view"].job.error_message
        assert loads == 1
        assert set(transcribed) == candidates
        assert out["view"].target == "trip"
        assert out["result"]["files"] == len(candidates)
        assert len(out["result"]["completed_files"]) == len(valid)
        assert out["result"]["skipped_files"] == ["trip/batch/conflict.mp4"]
        assert out["result"]["segments"] == len(valid)
        assert len(out["result"]["warnings"]) == 1
        for video in valid:
            probe = await asyncio.to_thread(probe_dict, video)
            assert len(
                [stream for stream in probe["streams"] if stream["codec_type"] == "subtitle"]
            ) == 1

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

    db_name = f"test_media_api_{uuid.uuid4().hex[:8]}"
    settings = settings_for(tree, db_name)
    try:
        with TestClient(create_app(settings)) as client:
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

            assert "/jobs?path=trip" in client.get("/page/trip").text
    finally:
        pymongo.MongoClient(MONGO_URL).drop_database(db_name)
