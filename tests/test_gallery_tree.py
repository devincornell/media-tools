'''The gallery's own structure: how it follows the disk, and how the user rearranges it without touching files.'''
from __future__ import annotations

import asyncio
import os
import shutil
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pymongo
import pytest

from mediatools.application import gallery_tree
from mediatools.application.errors import (
    GalleryConflictError,
    InvalidGalleryChangeError,
    LibraryConflictError,
    MediaFileNotFoundError,
)
from mediatools.application.gallery_tree import GalleryTree
from mediatools.application.libraries import Libraries
from mediatools.file_stat_result import FileStatResult
from mediatools.index_db import (
    GalleryEntry,
    GalleryTreeCollection,
    LibraryRecord,
    MediaDirIndexDoc,
)
from mediatools.index_db.mediadir_index_collection import IndexOtherFile, IndexVideoFile
from tests.tree_store import MemoryTree

MONGO_URL = os.environ.get("TEST_MONGODB_URL")


class Disk:
    '''Scans real folders the way the indexer does, with the content of a video as its hash.'''

    def __init__(self, *roots: Path):
        self.roots = roots

    async def find_by_path_prefix(self, prefix: Path) -> list[MediaDirIndexDoc]:
        docs = []
        for folder, _, _ in os.walk(prefix):
            files = [p for p in sorted(Path(folder).iterdir()) if p.is_file()]
            if not any(p.is_file() for p in Path(folder).rglob("*")):
                continue
            docs.append(MediaDirIndexDoc(
                path_str=folder, subpaths={},
                video_files={
                    p.name: IndexVideoFile(path_str=str(p), stat=FileStatResult.read_from_path(p), file_hash=p.read_text())
                    for p in files if p.suffix == ".mp4"
                },
                image_files={},
                other_files={
                    p.name: IndexOtherFile(path_str=str(p), stat=FileStatResult.read_from_path(p))
                    for p in files if p.suffix != ".mp4"
                },
            ))
        return docs


async def _nothing(prefix: Path) -> list[MediaDirIndexDoc]:
    return []


class Favorites:
    def __init__(self) -> None:
        self.moves: list[tuple[str, str]] = []

    async def move_prefix(self, old: str, new: str) -> int:
        self.moves.append((old, new))
        return 1


class World:
    def __init__(self, tmp_path: Path, store: MemoryTree | GalleryTreeCollection):
        self.movies, self.family = tmp_path / "movies", tmp_path / "family"
        for path in (
            "movies/trip/a.mp4", "movies/trip/b.mp4", "movies/trip/day 1/c.mp4", "movies/trip/notes.txt",
            "movies/top.mp4", "family/home.mp4",
        ):
            self.add(tmp_path / path)
        self.libraries = Libraries([
            LibraryRecord(name="Movies", path_str=str(self.movies)), LibraryRecord(name="Family", path_str=str(self.family)),
        ])
        self.favorites = Favorites()
        self.store = store
        self.tree = GalleryTree(self.libraries, store, Disk(self.movies, self.family), self.favorites)

    @staticmethod
    def add(path: Path, content: str | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content or f"content of {path.name}")

    async def shown(self, top: str = "Movies") -> set[str]:
        return {e.path + "/" if e.is_folder else e.path for e in await self.tree.beneath(top)}

    async def file(self, path: str) -> Path:
        entry = await self.tree.file(path)
        assert entry is not None and entry.file is not None, f"nothing at {path}"
        return Path(entry.file)

    def on_disk(self) -> set[str]:
        return {str(p.relative_to(self.movies.parent)) for p in self.movies.parent.rglob("*") if p.is_file()}


Body = Callable[[World], Awaitable[None]]


@pytest.fixture(params=["memory", pytest.param("mongodb", marks=pytest.mark.skipif(not MONGO_URL, reason="TEST_MONGODB_URL not set"))])
def world(request: pytest.FixtureRequest, tmp_path: Path) -> Callable[[Body], None]:
    '''Runs a test body on a freshly scanned gallery and checks that no file was touched by it.'''
    async def store() -> AsyncIterator[MemoryTree | GalleryTreeCollection]:
        if request.param == "memory":
            yield MemoryTree()
            return
        client: pymongo.AsyncMongoClient = pymongo.AsyncMongoClient(MONGO_URL)
        name = f"test_gallery_tree_{uuid.uuid4().hex[:8]}"
        try:
            collection = GalleryTreeCollection.from_database(client[name])
            await collection.create_indexes()
            yield collection
        finally:
            await client.drop_database(name)
            await client.aclose()

    async def main(body: Body) -> None:
        async for s in store():
            w = World(tmp_path, s)
            await w.tree.ensure()
            await body(w)
            for path, count in _places(await s.everything()).items():
                assert count == 1, f"{count} visible entries at {path}"

    return lambda body: asyncio.run(main(body))


def _places(entries: list[GalleryEntry]) -> dict[str, int]:
    places: dict[str, int] = {}
    for e in entries:
        if e.visible:
            places[e.path] = places.get(e.path, 0) + 1
    return places


MIRROR = {"Movies/trip/", "Movies/trip/a.mp4", "Movies/trip/b.mp4", "Movies/trip/notes.txt",
          "Movies/trip/day 1/", "Movies/trip/day 1/c.mp4", "Movies/top.mp4"}


def test_a_library_starts_as_a_mirror_of_its_folder(world):
    async def body(w: World) -> None:
        assert await w.shown() == MIRROR
        assert await w.file("Movies/trip/day 1/c.mp4") == w.movies / "trip/day 1/c.mp4"

    world(body)


def test_moving_and_renaming_never_touch_files_and_survive_a_rescan(world):
    async def body(w: World) -> None:
        before = w.on_disk()
        await w.tree.move(["Movies/trip/a.mp4", "Movies/trip/day 1"], "Movies/best/2024")
        await w.tree.rename("Movies/trip/b.mp4", "beach.mp4")
        await w.tree.rename("Movies/best", "Best of")
        await w.tree.move(["Movies/top.mp4"], "Family")
        expected = {"Movies/trip/", "Movies/trip/beach.mp4", "Movies/trip/notes.txt", "Movies/Best of/", "Movies/Best of/2024/",
                    "Movies/Best of/2024/a.mp4", "Movies/Best of/2024/day 1/", "Movies/Best of/2024/day 1/c.mp4"}
        assert await w.shown() == expected
        assert await w.shown("Family") == {"Family/home.mp4", "Family/top.mp4"}
        assert await w.file("Family/top.mp4") == w.movies / "top.mp4"
        await w.tree.sync(w.movies)
        assert await w.shown() == expected and w.on_disk() == before
        assert ("Movies/best", "Movies/Best of") in w.favorites.moves

    world(body)


def test_name_clashes_are_numbered_and_folders_merged(world):
    async def body(w: World) -> None:
        w.add(w.movies / "other/trip/a.mp4", "another a")
        w.add(w.movies / "other/trip/new.mp4")
        await w.tree.sync(w.movies)
        [moved] = await w.tree.move(["Movies/other/trip"], "Movies")
        assert moved.new == "Movies/trip"
        assert await w.shown() == MIRROR | {"Movies/other/", "Movies/trip/a (1).mp4", "Movies/trip/new.mp4"}
        assert await w.file("Movies/trip/a (1).mp4") == w.movies / "other/trip/a.mp4"
        # New files of both folders on disk belong to the merged one.
        w.add(w.movies / "other/trip/later.mp4")
        w.add(w.movies / "trip/later2.mp4")
        await w.tree.sync(w.movies)
        assert {"Movies/trip/later.mp4", "Movies/trip/later2.mp4"} <= await w.shown()

    world(body)


def test_a_folder_can_be_merged_into_its_parent_with_the_same_name_inside(world):
    async def body(w: World) -> None:
        w.add(w.movies / "x/x/x/deep.mp4")
        w.add(w.movies / "x/x/one.mp4")
        await w.tree.sync(w.movies)
        await w.tree.move(["Movies/x/x"], "Movies")
        assert {p for p in await w.shown() if p.startswith("Movies/x")} == {"Movies/x/", "Movies/x/one.mp4", "Movies/x/x (1)/", "Movies/x/x (1)/deep.mp4"}

    world(body)


def test_new_files_appear_where_their_folder_is_now(world):
    async def body(w: World) -> None:
        await w.tree.move(["Movies/trip"], "Movies/2024")
        w.add(w.movies / "trip/late.mp4")
        w.add(w.movies / "trip/day 2/d.mp4")
        await w.tree.sync(w.movies / "trip")
        assert {"Movies/2024/trip/late.mp4", "Movies/2024/trip/day 2/d.mp4"} <= await w.shown()
        assert "Movies/trip/" not in await w.shown()

    world(body)


def test_files_saved_for_a_new_gallery_folder_appear_in_it(world):
    async def body(w: World) -> None:
        await w.tree.move(["Movies/trip"], "Movies/old")
        await w.tree.create_folder("Movies/trip")
        folder = await w.tree.folder("Movies/trip")
        assert folder is not None
        # `movies/trip` on disk belongs to old/trip, so this folder must not claim it.
        assert folder.dirs == [str(w.movies / "trip (1)")] and not (w.movies / "trip (1)").exists()
        w.add(Path(folder.dirs[0]) / "export.mp4")
        await w.tree.sync(Path(folder.dirs[0]))
        assert "Movies/trip/export.mp4" in await w.shown()

    world(body)


def test_removed_items_stay_removed_until_restored(world):
    async def body(w: World) -> None:
        before = w.on_disk()
        [folder] = await w.tree.remove(["Movies/trip"])
        [file] = await w.tree.remove(["Movies/top.mp4"])
        assert (folder.path, folder.kind, folder.files) == ("Movies/trip", "folder", 4)
        await w.tree.sync(w.movies)
        assert await w.shown() == set() and w.on_disk() == before
        assert {r.path for r in await w.tree.removals()} == {"Movies/trip", "Movies/top.mp4"}
        assert await w.tree.restore([folder.id]) == ["Movies/trip"]
        assert await w.shown() == MIRROR - {"Movies/top.mp4"}
        with pytest.raises(MediaFileNotFoundError):
            await w.tree.restore([folder.id])
        await w.tree.restore([file.id])
        assert await w.shown() == MIRROR and await w.tree.removals() == []

    world(body)


def test_restoring_into_a_changed_gallery_loses_nothing(world):
    async def body(w: World) -> None:
        [one] = await w.tree.remove(["Movies/trip/a.mp4"])
        [rest] = await w.tree.remove(["Movies/trip"])
        await w.tree.create_folder("Movies/trip")
        await w.tree.move(["Movies/top.mp4"], "Movies/trip")
        await w.tree.rename("Movies/trip/top.mp4", "b.mp4")
        assert await w.tree.restore([rest.id, one.id]) in (["Movies/trip", "Movies/trip/a.mp4"], ["Movies/trip/a.mp4", "Movies/trip"])
        assert await w.shown() == (MIRROR - {"Movies/top.mp4"}) | {"Movies/trip/b (1).mp4"}
        assert await w.file("Movies/trip/b.mp4") == w.movies / "top.mp4"

    world(body)


def test_new_files_in_a_removed_folder_are_not_hidden(world):
    '''They would otherwise be deleted with it, although nobody has ever seen them.'''
    async def body(w: World) -> None:
        await w.tree.remove(["Movies/trip"])
        w.add(w.movies / "trip/new.mp4")
        (w.movies / "trip/a.mp4").write_text("a different video")
        await w.tree.sync(w.movies)
        assert await w.shown() == {"Movies/top.mp4", "Movies/trip/", "Movies/trip/new.mp4", "Movies/trip/a.mp4"}

    world(body)


def test_items_nobody_moved_follow_the_disk(world):
    async def body(w: World) -> None:
        (w.movies / "trip").rename(w.movies / "holiday")
        (w.movies / "top.mp4").rename(w.movies / "holiday/top2.mp4")
        await w.tree.sync(w.movies)
        assert await w.shown() == {p.replace("/trip/", "/holiday/") for p in MIRROR if p != "Movies/top.mp4"} | {"Movies/holiday/top2.mp4"}

    world(body)


def test_items_the_user_placed_stay_there_when_files_move_on_disk(world):
    async def body(w: World) -> None:
        await w.tree.move(["Movies/top.mp4"], "Movies/favorites")
        await w.tree.move(["Movies/trip"], "Movies/2024")
        [removal] = await w.tree.remove(["Movies/2024/trip/b.mp4"])
        (w.movies / "top.mp4").rename(w.movies / "renamed.mp4")
        (w.movies / "trip").rename(w.movies / "holiday")
        await w.tree.sync(w.movies)
        expected = {"Movies/favorites/", "Movies/favorites/top.mp4", "Movies/2024/", "Movies/2024/trip/", "Movies/2024/trip/a.mp4",
                    "Movies/2024/trip/notes.txt", "Movies/2024/trip/day 1/", "Movies/2024/trip/day 1/c.mp4"}
        assert await w.shown() == expected
        assert await w.file("Movies/favorites/top.mp4") == w.movies / "renamed.mp4"
        assert [r.id for r in await w.tree.removals()] == [removal.id]
        w.add(w.movies / "holiday/late.mp4")
        await w.tree.sync(w.movies)
        assert await w.shown() == expected | {"Movies/2024/trip/late.mp4"}

    world(body)


def test_a_placed_folder_is_recognized_even_if_its_old_place_is_scanned_first(world):
    async def body(w: World) -> None:
        await w.tree.move(["Movies/trip"], "Movies/2024")
        w.add(w.movies / "trip2/y.mp4")
        await w.tree.sync(w.movies)
        (w.movies / "a/new").mkdir(parents=True)
        for old in ("trip", "trip2"):
            shutil.move(w.movies / old, w.movies / "a/new" / old)
            await w.tree.sync(w.movies / old)
        await w.tree.sync(w.movies / "a")
        assert await w.shown() == {
            "Movies/top.mp4", "Movies/2024/", *(p.replace("/trip", "/2024/trip") for p in MIRROR if "/trip" in p),
            "Movies/a/", "Movies/a/new/", "Movies/a/new/trip2/", "Movies/a/new/trip2/y.mp4",
        }

    world(body)


def test_a_file_moved_between_libraries_keeps_its_place_however_they_are_scanned(world):
    async def body(w: World) -> None:
        for first in ("source", "destination"):
            source, target = w.movies / "trip/a.mp4", w.family / "a.mp4"
            await w.tree.move(["Movies/trip/a.mp4"], "Movies/kept")
            shutil.move(source, target)
            for root in (w.movies, w.family) if first == "source" else (w.family, w.movies):
                await w.tree.sync(root)
            assert await w.file("Movies/kept/a.mp4") == target
            assert await w.shown("Family") == {"Family/home.mp4"}
            shutil.move(target, source)
            await w.tree.sync(w.family)
            await w.tree.sync(w.movies)
            await w.tree.move(["Movies/kept/a.mp4"], "Movies/trip")

    world(body)


def test_files_that_vanish_for_a_while_return_to_their_place(world):
    async def body(w: World) -> None:
        await w.tree.move(["Movies/trip/a.mp4"], "Movies/kept")
        [removal] = await w.tree.remove(["Movies/trip/b.mp4"])
        away = w.movies.parent / "away"
        (w.movies / "trip").rename(away)
        await w.tree.sync(w.movies)
        assert await w.shown() == {"Movies/top.mp4", "Movies/kept/"}
        assert await w.tree.removals() == []
        away.rename(w.movies / "trip")
        await w.tree.sync(w.movies)
        assert await w.shown() == (MIRROR - {"Movies/trip/a.mp4", "Movies/trip/b.mp4"}) | {"Movies/kept/", "Movies/kept/a.mp4"}
        assert [r.id for r in await w.tree.removals()] == [removal.id]

    world(body)


def test_a_library_that_is_added_again_gets_its_arrangement_back(world):
    async def body(w: World) -> None:
        await w.tree.move(["Movies/trip/a.mp4"], "Movies/kept")
        await w.tree.create_folder("Movies/empty")
        await w.tree.move(["Movies/top.mp4"], "Family")
        await w.tree.remove(["Movies/trip/b.mp4"])
        shown, family = await w.shown(), await w.shown("Family")
        with pytest.raises(LibraryConflictError, match="1 file"):
            await w.tree.check_library_removal("Family")
        await w.tree.check_library_removal("Movies")

        record = w.libraries.get("Movies")
        assert record is not None
        w.libraries._items.pop("Movies")
        await w.tree.library_removed("Movies", record.path)
        assert await w.shown("Family") == {"Family/home.mp4"}
        w.libraries._items["Movies"] = record
        await w.tree.library_added("Movies")
        assert await w.shown() == shown and await w.shown("Family") == family
        assert [r.path for r in await w.tree.removals()] == ["Movies/trip/b.mp4"]

    world(body)


def test_a_library_can_be_added_again_long_after_it_was_removed(world, monkeypatch: pytest.MonkeyPatch):
    async def body(w: World) -> None:
        # A missing folder has the place of another one, which must not get in the way.
        (w.movies / "trip/day 1").rename(w.movies / "trip/day 2")
        await w.tree.sync(w.movies)
        await w.tree.rename("Movies/trip/day 2", "day 1")
        await w.tree.move(["Movies/trip/a.mp4"], "Movies/kept")
        await w.tree.remove(["Movies/trip/b.mp4"])
        shown = await w.shown()
        record = w.libraries._items.pop("Movies")
        await w.tree.library_removed("Movies", record.path)
        later = gallery_tree._now() + 2 * gallery_tree.KEEP_MISSING
        monkeypatch.setattr(gallery_tree, "_now", lambda: later)
        w.libraries._items["Movies"] = record
        scan, w.tree.dirs.find_by_path_prefix = w.tree.dirs.find_by_path_prefix, _nothing  # it isn't indexed yet
        await w.tree.library_added("Movies")
        w.tree.dirs.find_by_path_prefix = scan
        await w.tree.sync(w.movies)
        assert await w.shown() == shown
        assert [r.path for r in await w.tree.removals()] == ["Movies/trip/b.mp4"]

    world(body)


def test_folders_moved_between_libraries_survive_the_removal_of_either(world):
    async def body(w: World) -> None:
        for n in range(6):  # nested the other way round than on disk, which must not depend on any order
            w.add(w.movies / f"in{n}/x.mp4")
            w.add(w.movies / f"out{n}/x.mp4")
        await w.tree.sync(w.movies)
        for n in range(6):
            await w.tree.move([f"Movies/in{n}"], f"Movies/out{n}")
            await w.tree.move([f"Movies/out{n}"], "Family/nested")
        await w.tree.move(["Movies/trip"], "Family")
        await w.tree.move(["Family/home.mp4"], "Family/trip")
        movies = w.libraries._items.pop("Movies")
        await w.tree.library_removed("Movies", movies.path)
        folder = await w.tree.folder("Family/trip")
        assert folder is not None and folder.dirs == [str(w.family / "trip")]
        assert {"Family/trip/", "Family/trip/home.mp4", "Family/trip/day 1/"} <= await w.shown("Family")
        for entry in await w.tree.beneath("Family", ["folder"]):
            assert entry.dirs == [str(w.family / entry.path.removeprefix("Family/"))]

    world(body)


def test_new_files_of_a_folder_removed_from_a_library_that_is_gone(world):
    async def body(w: World) -> None:
        await w.tree.move(["Movies/trip"], "Family")
        await w.tree.remove(["Family/trip"])
        family = w.libraries._items.pop("Family")
        await w.tree.library_removed("Family", family.path)
        w.add(w.movies / "trip/new.mp4")
        await w.tree.sync(w.movies)
        assert "Movies/trip/new.mp4" in await w.shown()

    world(body)


def test_the_visible_one_of_several_copies_never_disappears(world):
    async def body(w: World) -> None:
        for path in ("p/d1/x.mp4", "p/d2/x.mp4"):
            w.add(w.movies / path, "same")
        for n in range(8):  # several times, since a wrong choice could be right by chance
            for name in ("clip.mp4", "copy.mp4"):
                w.add(w.movies / f"d{n}" / name, f"same {n}")
        await w.tree.sync(w.movies)
        await w.tree.remove(["Movies/p/d1/x.mp4", *(f"Movies/d{n}/clip.mp4" for n in range(8))])
        (w.movies / "p").rename(w.movies / "q")
        for n in range(8):
            (w.movies / f"d{n}/clip.mp4").unlink()
            (w.movies / f"d{n}/copy.mp4").rename(w.movies / f"d{n}/final.mp4")
        await w.tree.sync(w.movies)
        shown = await w.shown()
        assert "Movies/q/d2/x.mp4" in shown and "Movies/q/d1/x.mp4" not in shown
        assert {f"Movies/d{n}/final.mp4" for n in range(8)} <= shown

    world(body)


def test_invalid_changes_are_refused_before_anything_changes(world):
    async def body(w: World) -> None:
        for paths, dest in [
            (["Movies"], "Family"), (["Movies/trip"], "Movies/trip/day 1"), (["Movies/top.mp4"], "."),
            (["Movies/top.mp4"], "Nowhere/x"), (["Movies/top.mp4"], "Movies/a\nb"),
        ]:
            with pytest.raises(InvalidGalleryChangeError):
                await w.tree.move(paths, dest)
        with pytest.raises(MediaFileNotFoundError):
            await w.tree.move(["Movies/top.mp4", "Movies/none.mp4"], "Family")
        with pytest.raises(GalleryConflictError):
            await w.tree.rename("Movies/trip/a.mp4", "b.mp4")
        for name in ("a.mkv", "a", "..", "x/y.mp4", "é" * 200 + ".mp4"):
            with pytest.raises(InvalidGalleryChangeError):
                await w.tree.rename("Movies/trip/a.mp4", name)
        with pytest.raises(GalleryConflictError):
            await w.tree.create_folder("Movies/trip")
        with pytest.raises(InvalidGalleryChangeError):
            await w.tree.remove(["Family"])
        assert await w.shown() == MIRROR and await w.shown("Family") == {"Family/home.mp4"}

    world(body)


@pytest.mark.skipif(not MONGO_URL, reason="TEST_MONGODB_URL not set")
def test_only_one_process_changes_the_tree_at_a_time():
    async def main() -> None:
        client: pymongo.AsyncMongoClient = pymongo.AsyncMongoClient(MONGO_URL)
        name = f"test_gallery_tree_{uuid.uuid4().hex[:8]}"
        inside = most = 0

        async def change(store: GalleryTreeCollection) -> None:
            nonlocal inside, most
            async with store.lock():
                inside += 1
                most = max(most, inside)
                await asyncio.sleep(0.01)
                inside -= 1

        try:
            await asyncio.gather(*(change(GalleryTreeCollection.from_database(client[name])) for _ in range(8)))
        finally:
            await client.drop_database(name)
            await client.aclose()
        assert most == 1

    asyncio.run(main())
