"""Playlists: following videos around, concurrent changes, the HTTP API, and the MongoDB queries behind them."""
from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import pymongo
from fastapi.testclient import TestClient

from apps.api.dependencies import get_playlists, refresh_shared_state
from apps.api.main import create_app
from mediatools.application import (
    GalleryService,
    GalleryTree,
    Libraries,
    LiveSettings,
    MediaFileNotFoundError,
    PlaylistConflictError,
    PlaylistService,
)
from mediatools.client import GalleryClient
from mediatools.contracts import (
    PlaylistAddRequest,
    PlaylistCreateRequest,
    PlaylistOrderRequest,
    PlaylistRemoveRequest,
    PlaylistUpdateRequest,
    SubtitleCue,
    SubtitleTrack,
)
from mediatools.file_stat_result import FileStatResult
from mediatools.index_db import (
    FavoriteCollection,
    GalleryTreeCollection,
    MediaDirIndexDoc,
    MediaIndexDB,
    PlaylistCollection,
    PlaylistNameTakenError,
    PlaylistRecord,
    SiteSettings,
    VideoIndexDoc,
)
from mediatools.index_db.mediadir_index_collection import IndexVideoFile
from mediatools.video.ffmpeg import ProbeInfo
from tests.tree_store import MemoryTree
from tests.tree_store import NoFavorites as NoFolderFavorites

MONGO_URL = os.environ.get("TEST_MONGODB_URL")


class FakeStore:
    def __init__(self) -> None:
        self.records: dict[str, PlaylistRecord] = {}
        self.before_replace = lambda: None

    async def list_all(self) -> list[PlaylistRecord]:
        return sorted(self.records.values(), key=lambda r: r.updated_at, reverse=True)

    async def get(self, playlist_id: str) -> PlaylistRecord | None:
        return self.records.get(playlist_id)

    async def insert(self, record: PlaylistRecord) -> None:
        self._check_name(record)
        self.records[record.id] = record

    async def replace(self, record: PlaylistRecord, expected_revision: int) -> bool:
        self.before_replace()
        if self.records[record.id].revision != expected_revision:
            return False
        self._check_name(record)
        self.records[record.id] = record
        return True

    async def delete(self, playlist_id: str) -> bool:
        return self.records.pop(playlist_id, None) is not None

    def _check_name(self, record: PlaylistRecord) -> None:
        if any(r.name_key == record.name_key and r.id != record.id for r in self.records.values()):
            raise PlaylistNameTakenError(record.name)


class FakeIndex:
    '''The folder and video indexes, set up as {folder: {file name: hash}}.'''

    def __init__(self, root: Path, stat: FileStatResult) -> None:
        self.root, self.stat = root, stat
        self.folders: dict[str, dict[str, str]] = {}
        self.unprobed: set[str] = set()

    def _files(self, folder: str) -> list[IndexVideoFile]:
        return [
            IndexVideoFile(path_str=str(self.root / folder / n), stat=self.stat, file_hash=h)
            for n, h in self.folders.get(folder, {}).items()
        ]

    async def find_by_path_prefix(self, prefix: Path) -> list[MediaDirIndexDoc]:
        return [
            MediaDirIndexDoc(path_str=str(self.root / folder), subpaths={}, image_files={}, other_files={},
                             video_files={f.name: f for f in self._files(folder)})
            for folder in self.folders if (self.root / folder).is_relative_to(prefix)
        ]

    async def durations(self, file_hashes):
        return {h: 60.0 for h in file_hashes if h not in self.unprobed}

    async def find_many(self, file_hashes):
        return {h: video_doc(Path(f"/x/{h}.mp4"), h, self.stat) for h in file_hashes if h not in self.unprobed}


class NoFavorites:
    async def among(self, file_hashes) -> set[str]:
        return set()


def video_doc(path: Path, file_hash: str, stat: FileStatResult, **extra: object) -> VideoIndexDoc:
    return VideoIndexDoc(path_str=str(path), file_hash=file_hash, stat=stat, probe=ProbeInfo(
        fname=str(path), nb_streams=1, nb_programs=0, format_name="mp4", format_long_name="MP4", start_time="0",
        bit_rate=None, dur="60", size=4, probe_score=100, tags={}, video_streams=[], audio_streams=[], other_streams=[],
    ), **extra)  # type: ignore[arg-type]


@pytest.fixture
def stat(tmp_path: Path) -> FileStatResult:
    (tmp_path / "file").write_bytes(b"data")
    return FileStatResult.read_from_path(tmp_path / "file")


@pytest.fixture
def index(tmp_path: Path, stat: FileStatResult) -> FakeIndex:
    index = FakeIndex(tmp_path / "media", stat)
    index.folders = {".": {"a.mp4": "ha", "b.mp4": "hb", "broken.mp4": "hx"}, "trip": {"d.mp4": "hd", "c.mp4": "hc"}}
    index.unprobed = {"hx"}
    return index


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def service(tmp_path: Path, index: FakeIndex, store: FakeStore) -> PlaylistService:
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    (thumbs / "hc.gif").write_bytes(b"GIF89a")
    libraries = Libraries.of(media=index.root)
    tree = GalleryTree(libraries=libraries, store=MemoryTree(), dirs=index, favorites=NoFolderFavorites())
    gallery = GalleryService(
        libraries=libraries, settings=LiveSettings(SiteSettings(thumb_path=thumbs)), tree=tree, videos=index,  # type: ignore[arg-type]
        favorites=NoFavorites(), favorite_folders=NoFavorites(),
    )
    asyncio.run(tree.ensure())
    return PlaylistService(store=store, tree=tree, videos=index, gallery=gallery)


def create(service: PlaylistService, *paths: str, name: str = "Mix") -> str:
    return asyncio.run(service.create(PlaylistCreateRequest(name=name, paths=list(paths)))).id


def rescan(service: PlaylistService) -> None:
    for root in service.tree.libraries.roots:
        asyncio.run(service.tree.sync(root))


def shown(service: PlaylistService, playlist_id: str) -> list[tuple[str, str | None]]:
    '''(hash, current path or None if unavailable) of each item, after a scan.'''
    rescan(service)
    view = asyncio.run(service.get(playlist_id))
    return [(i.hash, i.video.vid_path_rel if i.video else None) for i in view.items]


def test_folders_add_their_videos_and_each_video_is_added_once(service: PlaylistService):
    pid = create(service, "media/b.mp4")
    result = asyncio.run(service.add(pid, PlaylistAddRequest(paths=["media/trip", "media", "media/b.mp4"])))
    assert (result.added, result.already_present) == (3, 1)  # broken.mp4 can't be played
    assert [h for h, _ in shown(service, pid)] == ["hb", "hc", "hd", "ha"]
    assert (result.playlist.num_videos, result.playlist.duration, result.playlist.cover_hashes) == (4, 240.0, ["hc"])


@pytest.mark.parametrize("path", ["media/gone.mp4", "media/broken.mp4", "media/nope"])
def test_adding_something_without_videos_changes_nothing(service: PlaylistService, path: str):
    pid = create(service)
    with pytest.raises(MediaFileNotFoundError, match=path):
        asyncio.run(service.add(pid, PlaylistAddRequest(paths=["media/a.mp4", path])))
    assert shown(service, pid) == []


def test_items_follow_moves_and_in_place_changes(service: PlaylistService, index: FakeIndex):
    pid = create(service, "media/a.mp4", "media/b.mp4")
    index.folders = {".": {"b.mp4": "hb"}, "trip": {"renamed.mp4": "ha"}}
    assert shown(service, pid) == [("ha", "media/trip/renamed.mp4"), ("hb", "media/b.mp4")]
    # Only found if the move was remembered: the file at its new path now has other contents.
    index.folders["trip"] = {"renamed.mp4": "ha2"}
    assert shown(service, pid) == [("ha2", "media/trip/renamed.mp4"), ("hb", "media/b.mp4")]
    index.folders["trip"] = {"again.mp4": "ha2"}
    assert shown(service, pid)[0] == ("ha2", "media/trip/again.mp4")


def test_swapped_names_do_not_mix_up_videos(service: PlaylistService, index: FakeIndex):
    pid = create(service, "media/a.mp4", "media/b.mp4")
    index.folders["."] = {"a.mp4": "hb", "b.mp4": "ha"}
    assert shown(service, pid) == [("ha", "media/b.mp4"), ("hb", "media/a.mp4")]


def test_missing_videos_stay_and_come_back(service: PlaylistService, index: FakeIndex):
    pid = create(service, "media/trip", "media/a.mp4")
    folder = index.folders.pop("trip")
    assert shown(service, pid) == [("hc", None), ("hd", None), ("ha", "media/a.mp4")]
    index.folders["trip"] = folder
    assert shown(service, pid)[0] == ("hc", "media/trip/c.mp4")


def test_reorder_keeps_additions_and_removals_made_meanwhile(service: PlaylistService):
    pid = create(service, "media/a.mp4", "media/b.mp4", "media/trip/c.mp4")
    asyncio.run(service.remove(pid, PlaylistRemoveRequest(hashes=["hb"])))
    asyncio.run(service.add(pid, PlaylistAddRequest(paths=["media/trip/d.mp4"])))
    asyncio.run(service.reorder(pid, PlaylistOrderRequest(hashes=["hc", "hb", "ha"])))  # from before both changes
    assert [h for h, _ in shown(service, pid)] == ["hc", "ha", "hd"]


def test_simultaneous_changes_are_both_kept(service: PlaylistService, store: FakeStore):
    pid = create(service, "media/a.mp4")

    def rename_first() -> None:
        store.before_replace = lambda: None
        record = store.records[pid]
        store.records[pid] = record.model_copy(update={"name": "New", "name_key": "new", "revision": record.revision + 1})

    store.before_replace = rename_first
    asyncio.run(service.add(pid, PlaylistAddRequest(paths=["media/b.mp4"])))
    assert store.records[pid].name == "New" and [i.hash for i in store.records[pid].items] == ["ha", "hb"]


def test_names_are_unique_and_copies_get_a_free_one(service: PlaylistService):
    pid = create(service, "media/a.mp4", name="Mix")
    with pytest.raises(PlaylistConflictError):
        create(service, name="MIX")
    assert [asyncio.run(service.duplicate(pid)).name for _ in range(2)] == ["Mix (copy)", "Mix (copy 2)"]
    asyncio.run(service.update(pid, PlaylistUpdateRequest(name="mix")))  # its own name in another case is free
    with pytest.raises(PlaylistConflictError):
        asyncio.run(service.update(pid, PlaylistUpdateRequest(name="mix (COPY)")))


def test_playlist_api(service: PlaylistService, index: FakeIndex):
    app = create_app()
    app.dependency_overrides[refresh_shared_state] = lambda: None
    app.dependency_overrides[get_playlists] = lambda: service
    client = TestClient(app)
    index.folders["."]["a #1.mp4"] = "h1"
    rescan(service)

    sdk = GalleryClient(http_client=client)
    pid = sdk.create_playlist("  Röad trip ", ["media/a #1.mp4"]).id
    assert sdk.add_to_playlist(pid, ["media/trip"]).added == 2
    url = f"/api/playlists/{pid}"
    assert [p.contains for p in sdk.list_playlists(contains="hc")] == [True]
    assert client.put(f"{url}/order", json={"hashes": ["hd", "h1"]}).json()["num_videos"] == 3
    assert [i.hash for i in sdk.get_playlist(pid).items] == ["hd", "h1", "hc"]
    assert client.post(f"{url}/items/remove", json={"hashes": ["hc", "h-unknown"]}).json()["num_videos"] == 2
    del index.folders["trip"]
    rescan(service)

    export = client.get(f"{url}/export.m3u8")
    assert export.text == "#EXTM3U\n#PLAYLIST:Röad trip\n#EXTINF:60,A #1\nhttp://testserver/video/media/a%20%231.mp4\n"
    assert "R%C3%B6ad%20trip.m3u8" in export.headers["content-disposition"]

    assert client.post("/api/playlists", json={"name": "röad TRIP"}).status_code == 409
    assert client.post("/api/playlists", json={"name": "  "}).status_code == 422
    assert client.post(f"{url}/items", json={"paths": ["../etc"]}).status_code == 404
    page = client.get(f"/playlists/{pid}")
    assert page.status_code == 200
    assert "/static/video_seek.js" in page.text
    assert 'id="back10Btn"' in page.text and 'id="forward10Btn"' in page.text
    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == client.delete(url).status_code == 404


@pytest.mark.skipif(not MONGO_URL, reason="TEST_MONGODB_URL not set")
def test_playlists_in_mongodb(tmp_path: Path, stat: FileStatResult):
    async def main() -> None:
        name = f"test_playlists_{uuid.uuid4().hex[:8]}"
        client: pymongo.AsyncMongoClient = pymongo.AsyncMongoClient(MONGO_URL)
        try:
            db = client[name]
            index = await MediaIndexDB.from_client(db)  # type: ignore[arg-type]
            store = PlaylistCollection.from_database(db)
            await store.create_indexes()
            root = tmp_path / "media"

            async def put(folder: Path, files: dict[str, str]) -> None:
                await index.dirs.upsert_directory(MediaDirIndexDoc(
                    path_str=str(folder), subpaths={}, image_files={}, other_files={},
                    video_files={n: IndexVideoFile(path_str=str(folder / n), stat=stat, file_hash=h) for n, h in files.items()},
                ))

            await put(root, {"a.mp4": "ha", "b.mp4": "hb"})
            await put(root / "trip", {})
            transcript = SubtitleTrack(index=-1, title="t", language="en", codec="whisper", is_default=False, is_forced=False,
                                       cues=[SubtitleCue(start=i, end=i + 1, text="hi") for i in range(3)], webvtt="WEBVTT")
            await index.videos.insert(video_doc(root / "a.mp4", "ha", stat, whisper_track=transcript))
            await index.videos.insert(video_doc(root / "b.mp4", "hb", stat))

            libraries = Libraries.of(media=root)
            favorites = FavoriteCollection.from_database(db)
            tree_store = GalleryTreeCollection.from_database(db)
            await tree_store.create_indexes()
            tree = GalleryTree(libraries=libraries, store=tree_store, dirs=index.dirs, favorites=NoFolderFavorites())
            await tree.ensure()
            gallery = GalleryService(
                libraries=libraries, settings=LiveSettings(SiteSettings(thumb_path=tmp_path)), tree=tree,
                videos=index.videos, favorites=favorites, favorite_folders=favorites,
            )
            combined = await gallery.combined_transcripts(["media"])
            assert combined.text == "=== media/a.mp4 ===\n\nhi\nhi\nhi\n"
            assert combined.without_transcript == ["media/b.mp4"]
            service = PlaylistService(store=store, tree=tree, videos=index.videos, gallery=gallery)
            pid = (await service.create(PlaylistCreateRequest(name="Mix", paths=["media"]))).id
            with pytest.raises(PlaylistConflictError):
                await service.create(PlaylistCreateRequest(name="mix"))
            await put(root, {"b.mp4": "hb"})
            await put(root / "trip", {"moved.mp4": "ha"})
            await tree.sync(root)

            videos = [i.video for i in (await service.get(pid)).items]
            assert [(v.vid_path_rel, v.duration, v.has_subtitles) for v in videos if v] == [
                ("media/trip/moved.mp4", 60.0, True), ("media/b.mp4", 60.0, False),
            ]
            stored = await store.get(pid)
            assert stored is not None and stored.items[0].path == "media/trip/moved.mp4"
            assert not await store.replace(stored, stored.revision - 1)
        finally:
            await client.drop_database(name)
            await client.aclose()

    asyncio.run(main())
