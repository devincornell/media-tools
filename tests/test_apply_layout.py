'''Applying the gallery to the disk: the only thing that moves or deletes files after rearranging the gallery.'''
from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

import pymongo
import pytest

from apps.api.composition import Services, build_services
from apps.api.settings import ServerConfig, Settings
from mediatools.application.errors import GalleryConflictError, InvalidJobRequestError
from mediatools.contracts import (
    ApplyLayoutRequest,
    CleanupRequest,
    LibraryAddRequest,
    ReindexRequest,
    SettingsUpdate,
    ThumbnailsRequest,
)

MONGO_URL = os.environ.get("TEST_MONGODB_URL")
pytestmark = pytest.mark.skipif(not MONGO_URL, reason="TEST_MONGODB_URL not set")


class World:
    def __init__(self, tmp_path: Path, services: Services, client: pymongo.AsyncMongoClient, db: str):
        self.root, self.s, self.client, self.db = tmp_path, services, client, db

    def add(self, path: str) -> None:
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(f"content of {path}")

    def files(self) -> dict[str, str]:
        '''Every file with the path its content was written to first.'''
        return {
            str(p.relative_to(self.root)): p.read_text().removeprefix("content of ")
            for lib in ("movies", "family") for p in (self.root / lib).rglob("*") if p.is_file()
        }

    def folders(self) -> set[str]:
        return {str(p.relative_to(self.root)) for p in (self.root / "movies").rglob("*") if p.is_dir()}

    async def run(self, request: object) -> dict:
        job = await self.s.media_jobs.submit(request)  # type: ignore[arg-type]
        await self.s.worker.run_once()
        view = await self.s.media_jobs.get(job.id)
        assert view.job.status == "succeeded", view.job.error_message
        return dict(view.result or {})

    async def apply(self, library: str | None = None, delete: bool = False) -> dict:
        plan = await self.s.disk_layout.plan(library, delete)
        return await self.run(ApplyLayoutRequest(
            library=library, fingerprint=plan.fingerprint, delete_removed=delete,
            confirm_deletions=plan.deletion_count if delete else None,
        ))

    async def gallery(self) -> set[str]:
        return {e.path for e in await self.s.gallery_tree.beneath(".")}

    async def check_in_sync(self) -> None:
        '''The disk, the file index and the gallery must all agree, also after a full rescan.'''
        shown = await self.gallery()
        plan = await self.s.disk_layout.plan()
        assert (plan.move_count, plan.problem_count) == (0, 0)
        def indexed(tree: object) -> set[tuple[str, int]]:
            return {(f.path, f.files) for f in tree.folders}  # type: ignore[attr-defined]
        before = indexed(await self.s.browser.tree())
        await self.run(ReindexRequest(path="."))
        assert indexed(await self.s.browser.tree()) == before
        assert await self.gallery() == shown


FILES = ("movies/trip/a.mp4", "movies/trip/b.mp4", "movies/trip/notes.txt", "movies/trip/day/c.mp4", "movies/top.mp4", "family/home.mp4")


@pytest.fixture
def world(tmp_path: Path) -> Callable[[Callable[[World], Awaitable[None]]], None]:
    async def main(body: Callable[[World], Awaitable[None]]) -> None:
        name = f"test_apply_layout_{uuid.uuid4().hex[:8]}"
        client: pymongo.AsyncMongoClient = pymongo.AsyncMongoClient(MONGO_URL)
        try:
            config = ServerConfig.from_settings(Settings(site_mongodb_url=MONGO_URL, site_database_name=name))
            services = await build_services(config, client[name])
            await services.settings_admin.update(SettingsUpdate(thumb_path=str(tmp_path / "thumbs")))
            w = World(tmp_path, services, client, name)
            for path in FILES:
                w.add(path)
            for lib in ("movies", "family"):
                await services.library_admin.add(LibraryAddRequest(path=str(tmp_path / lib), name=lib, scan=False))
            await w.run(ReindexRequest(path="."))
            await body(w)
        finally:
            await client.drop_database(name)
            await client.aclose()

    return lambda body: asyncio.run(main(body))


def test_the_disk_gets_the_structure_of_the_gallery(world):
    async def body(w: World) -> None:
        tree = w.s.gallery_tree
        await tree.move(["movies/trip"], "movies/2024")
        await tree.rename("movies/2024/trip/a.mp4", "beach.mp4")
        await tree.move(["movies/top.mp4"], "family/from movies")
        await tree.create_folder("movies/empty")
        assert set(w.files()) == set(FILES)
        plan = await w.s.disk_layout.plan()
        assert (plan.move_count, plan.deletion_count, plan.problem_count) == (5, 0, 0)
        shown = await w.gallery()
        result = await w.apply()
        assert (result["moved"], result["deleted"], result["skipped_count"]) == (5, 0, 0)
        assert w.files() == {
            "movies/2024/trip/beach.mp4": "movies/trip/a.mp4", "movies/2024/trip/b.mp4": "movies/trip/b.mp4",
            "movies/2024/trip/notes.txt": "movies/trip/notes.txt", "movies/2024/trip/day/c.mp4": "movies/trip/day/c.mp4",
            "family/from movies/top.mp4": "movies/top.mp4", "family/home.mp4": "family/home.mp4",
        }
        assert w.folders() == {"movies/2024", "movies/2024/trip", "movies/2024/trip/day", "movies/empty"}
        assert await w.gallery() == shown
        await w.check_in_sync()
        # From now on, new files in these folders appear where the folders are.
        w.add("movies/2024/trip/late.mp4")
        await w.run(ReindexRequest(path="movies/2024"))
        assert "movies/2024/trip/late.mp4" in await w.gallery()

    world(body)


def test_files_and_folders_can_trade_places(world):
    async def body(w: World) -> None:
        tree = w.s.gallery_tree
        for old, new in [("trip/a.mp4", "x.mp4"), ("trip/b.mp4", "a.mp4"), ("trip/x.mp4", "b.mp4"), ("trip", "x"), ("x/day", "trip")]:
            await tree.rename(f"movies/{old}", new)
        await tree.move(["movies/x/trip"], "movies")
        await tree.rename("movies/x", "day")
        await tree.move(["movies/day"], "movies/trip")
        await w.apply()
        assert w.files() == {
            "movies/trip/day/a.mp4": "movies/trip/b.mp4", "movies/trip/day/b.mp4": "movies/trip/a.mp4",
            "movies/trip/day/notes.txt": "movies/trip/notes.txt", "movies/trip/c.mp4": "movies/trip/day/c.mp4",
            "movies/top.mp4": "movies/top.mp4", "family/home.mp4": "family/home.mp4",
        }
        await w.check_in_sync()

    world(body)


def test_removed_files_are_only_deleted_when_that_was_confirmed(world):
    async def body(w: World) -> None:
        tree = w.s.gallery_tree
        await tree.remove(["movies/trip/day", "movies/top.mp4"])
        await tree.move(["movies/trip/a.mp4"], "movies")
        result = await w.apply()
        assert (result["moved"], result["deleted"]) == (1, 0)
        assert {"movies/trip/day/c.mp4", "movies/top.mp4"} <= set(w.files())
        assert len(await tree.removals()) == 2

        plan = await w.s.disk_layout.plan(None, True)
        assert (plan.move_count, plan.deletion_count) == (0, 2)
        with pytest.raises(ValueError, match="confirm_deletions"):
            ApplyLayoutRequest(fingerprint=plan.fingerprint, delete_removed=True)
        with pytest.raises(InvalidJobRequestError, match="2 file"):
            await w.run(ApplyLayoutRequest(fingerprint=plan.fingerprint, delete_removed=True, confirm_deletions=1))
        with pytest.raises(GalleryConflictError):  # the plan without deletions was not a confirmation of this
            await w.run(ApplyLayoutRequest(
                fingerprint=(await w.s.disk_layout.plan()).fingerprint, delete_removed=True, confirm_deletions=2,
            ))
        result = await w.apply(delete=True)
        assert result["deleted"] == 2 and "movies/trip/day" not in w.folders()
        assert set(w.files()) == {"movies/a.mp4", "movies/trip/b.mp4", "movies/trip/notes.txt", "family/home.mp4"}
        assert await tree.removals() == []
        await w.check_in_sync()

    world(body)


def test_what_changed_after_the_review_is_not_deleted(world):
    async def body(w: World) -> None:
        tree = w.s.gallery_tree
        [restored] = await tree.remove(["movies/trip/a.mp4"])
        await tree.remove(["movies/trip/b.mp4", "movies/trip/notes.txt"])
        plan = await w.s.disk_layout.plan(None, True)
        request = ApplyLayoutRequest(fingerprint=plan.fingerprint, delete_removed=True, confirm_deletions=3)
        job = await w.s.media_jobs.submit(request)
        await tree.restore([restored.id])
        await tree.remove(["movies/top.mp4"])
        (w.root / "movies/trip/b.mp4").write_text("content of a new video that took its place")
        await w.s.worker.run_once()
        assert (await w.s.media_jobs.get(job.id)).job.status == "succeeded"
        assert set(FILES) - set(w.files()) == {"movies/trip/notes.txt"}

        with pytest.raises(GalleryConflictError):
            await w.s.media_jobs.submit(request)

    world(body)


def test_only_reviewed_files_can_be_deleted(world):
    async def body(w: World) -> None:
        tree = w.s.gallery_tree
        await tree.remove(["movies/trip/a.mp4", "movies/trip/notes.txt", "movies/top.mp4"])
        away = w.root / "away.mp4"
        (w.root / "movies/trip/a.mp4").rename(away)
        await w.run(ReindexRequest(path="."))
        plan = await w.s.disk_layout.plan(None, True)
        assert plan.deletion_count == 2 and plan.problem_count == 0  # a.mp4 is missing, so it isn't mentioned
        # Both are scanned again before the deletions run, so that the index knows them as they are now.
        scan = await w.s.media_jobs.submit(ReindexRequest(path="."))
        job = await w.s.media_jobs.submit(ApplyLayoutRequest(fingerprint=plan.fingerprint, delete_removed=True, confirm_deletions=2))
        away.rename(w.root / "movies/trip/a.mp4")
        os.utime(w.root / "movies/trip/notes.txt", (1, 1))
        for _ in range(2):
            await w.s.worker.run_once()
        for submitted in (scan, job):
            assert (await w.s.media_jobs.get(submitted.id)).job.status == "succeeded"
        assert set(FILES) - set(w.files()) == {"movies/top.mp4"}
        assert {r.path for r in await tree.removals()} == {"movies/trip/a.mp4", "movies/trip/notes.txt"}

    world(body)


def test_cleanup_keeps_the_copy_that_the_gallery_shows(world):
    async def body(w: World) -> None:
        for name in ("clip.mp4", "clip (1).mp4"):
            (w.root / "movies" / name).write_text("the same video")
        await w.run(ReindexRequest(path="."))
        await w.s.gallery_tree.remove(["movies/clip (1).mp4"])
        await w.run(CleanupRequest(path="movies", delete_duplicates=True, dry_run=False))
        assert "movies/clip.mp4" in w.files() and "movies/clip (1).mp4" not in w.files()
        assert "movies/clip.mp4" in await w.gallery()
        # A copy that hasn't been scanned yet is also worth more than a removed one.
        await w.s.gallery_tree.remove(["movies/clip.mp4"])
        (w.root / "movies/c.mp4").write_text("the same video")
        await w.run(CleanupRequest(path="movies", delete_duplicates=True, dry_run=False))
        assert "movies/c.mp4" in await w.gallery() and "movies/clip.mp4" not in w.files()

    world(body)


def test_nothing_is_overwritten(world):
    async def body(w: World) -> None:
        tree = w.s.gallery_tree
        await tree.remove(["movies/top.mp4"])
        await tree.move(["movies/trip/a.mp4"], "movies")
        await tree.rename("movies/a.mp4", "top.mp4")       # the removed file is still there
        await tree.rename("movies/trip/b.mp4", "new.mp4")  # an unscanned file has this name
        w.add("movies/trip/new.mp4")
        await tree.rename("movies/trip/day/c.mp4", "b.mp4")
        await tree.move(["movies/trip/day/b.mp4"], "movies/trip")  # waits for b.mp4, which can't move
        before = w.files()
        plan = await w.s.disk_layout.plan()
        assert plan.move_count == 0
        assert {p.path for p in plan.problems} == {"movies/top.mp4", "movies/trip/new.mp4", "movies/trip/b.mp4"}
        with pytest.raises(InvalidJobRequestError, match="nothing to do"):
            await w.apply()
        assert w.files() == before
        # Deleting the removed file frees its place.
        result = await w.apply(delete=True)
        assert (result["moved"], result["deleted"], result["skipped_count"]) == (1, 1, 2)
        assert w.files()["movies/top.mp4"] == "movies/trip/a.mp4"
        assert w.files()["movies/trip/new.mp4"] == "movies/trip/new.mp4"

    world(body)


def test_a_failed_exchange_puts_the_file_back(world, monkeypatch: pytest.MonkeyPatch):
    from mediatools.application.media_jobs import fileops

    async def body(w: World) -> None:
        tree = w.s.gallery_tree
        for old, new in [("a.mp4", "x.mp4"), ("b.mp4", "a.mp4"), ("x.mp4", "b.mp4")]:
            await tree.rename(f"movies/trip/{old}", new)
        real = fileops.place_file

        def place(src: Path, dst: Path, tag: str) -> bool:
            if src.name in ("a.mp4", "b.mp4") and dst.name in ("a.mp4", "b.mp4"):
                raise PermissionError(13, "Permission denied")
            return real(src, dst, tag)

        monkeypatch.setattr(fileops, "place_file", place)
        result = await w.apply()
        assert result["moved"] == 0 and result["skipped_count"] == 2
        assert w.files() == {f: f for f in FILES}
        assert (await w.s.disk_layout.plan()).move_count == 2

    world(body)


def test_a_job_that_was_stopped_halfway_leaves_everything_consistent(world, monkeypatch: pytest.MonkeyPatch):
    from mediatools.application.media_jobs import fileops

    async def body(w: World) -> None:
        await w.s.gallery_tree.rename("movies/trip", "holiday")
        shown = await w.gallery()
        plan = await w.s.disk_layout.plan()
        job = await w.s.media_jobs.submit(ApplyLayoutRequest(fingerprint=plan.fingerprint))
        real, moved = fileops.place_file, []

        def stop_after_two(src: Path, dst: Path, tag: str) -> bool:
            if len(moved) == 2:
                raise RuntimeError("the worker was stopped")
            moved.append(src)
            return real(src, dst, tag)

        monkeypatch.setattr(fileops, "place_file", stop_after_two)
        await w.s.worker.run_once()
        monkeypatch.setattr(fileops, "place_file", real)
        await w.s.job_manager.cancel(job.id)
        assert len(w.files()) == len(FILES) and await w.gallery() == shown
        await w.run(ReindexRequest(path="."))
        assert await w.gallery() == shown
        assert (await w.apply())["moved"] == 2
        assert "movies/trip" not in w.folders()
        await w.check_in_sync()

    world(body)


def test_files_reached_through_links_are_left_alone(world):
    '''The same file is shown twice, so deleting one of the two would take the other with it.'''
    async def body(w: World) -> None:
        (w.root / "movies/link").symlink_to(w.root / "movies/trip")
        await w.run(ReindexRequest(path="."))
        await w.s.gallery_tree.remove(["movies/link"])
        plan = await w.s.disk_layout.plan(None, True)
        assert plan.deletion_count == 0 and plan.problem_count == 4
        assert all("symbolic link" in p.reason for p in plan.problems)
        # The other way round, what the link shows would be lost.
        await w.s.gallery_tree.restore([r.id for r in await w.s.gallery_tree.removals()])
        await w.s.gallery_tree.remove(["movies/trip"])
        plan = await w.s.disk_layout.plan(None, True)
        assert plan.deletion_count == 0 and plan.problem_count == 4
        await w.s.gallery_tree.remove(["movies/link"])
        assert (await w.s.disk_layout.plan(None, True)).deletion_count == 4

    world(body)


def test_one_library_can_be_applied_alone(world):
    async def body(w: World) -> None:
        tree = w.s.gallery_tree
        await tree.rename("movies/top.mp4", "best.mp4")
        await tree.rename("family/home.mp4", "house.mp4")
        await w.apply("family")
        assert {"movies/top.mp4", "family/house.mp4"} <= set(w.files())
        assert (await w.s.disk_layout.plan()).move_count == 1

    world(body)


def test_jobs_on_a_gallery_folder_use_its_files_wherever_they_are(world):
    async def body(w: World) -> None:
        tree = w.s.gallery_tree
        await tree.move(["movies/trip/a.mp4", "family/home.mp4"], "movies/picked")
        w.add("family/new.mp4")
        await w.run(ReindexRequest(path="movies/picked", in_gallery=True))
        assert "family/new.mp4" in await w.gallery()  # its folder on disk was scanned
        result = await w.run(ThumbnailsRequest(path="movies/picked", in_gallery=True))
        assert result["videos"] == 2
        await tree.create_folder("movies/nothing")
        with pytest.raises(InvalidJobRequestError, match="on disk"):
            await w.run(ReindexRequest(path="movies/nothing", in_gallery=True))

    world(body)


def test_an_existing_index_becomes_the_gallery_without_a_scan(world):
    async def body(w: World) -> None:
        shown = await w.gallery()
        await w.client[w.db]["gallery_tree"].drop()
        config = ServerConfig.from_settings(Settings(site_mongodb_url=MONGO_URL, site_database_name=w.db))
        w.s = await build_services(config, w.client[w.db])
        assert await w.gallery() == shown == {e.rsplit("/", n)[0] for e in FILES for n in range(3) if "/" in e.rsplit("/", n)[0]}

    world(body)
