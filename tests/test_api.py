"""Tests for the gallery use cases, the FastAPI app, and the HTTP SDK, using an in-memory index."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from apps.api.dependencies import (
    get_browser,
    get_disk_layout,
    get_favorites,
    get_folder_favorites,
    get_gallery,
    get_gallery_tree,
    get_media_jobs,
    get_picker,
    get_renderer,
    get_settings_admin,
    refresh_shared_state,
)
from apps.api.main import create_app
from apps.api.rendering import PageRenderer
from mediatools.application import (
    BrowserService,
    DirectoryNotIndexedError,
    DiskLayoutService,
    FavoriteService,
    FolderFavoriteService,
    GalleryService,
    Libraries,
    LiveSettings,
    MediaFileNotFoundError,
    PathOutsideRootError,
)
from mediatools.application.folder_picker import FolderPicker
from mediatools.client import GalleryClient
from mediatools.contracts import (
    DirectoryPage,
    FlowCacheClearView,
    SubtitleCue,
    SubtitleTrack,
)
from mediatools.file_stat_result import FileStatResult
from mediatools.index_db import (
    DirectorySizeRow,
    MediaDirIndexDoc,
    SiteSettings,
    VideoFileNotFoundError,
    VideoIndexDoc,
    index_hash_func,
    path_prefix_regex,
)
from mediatools.index_db.mediadir_index_collection import (
    IndexImageFile,
    IndexOtherFile,
    IndexVideoFile,
)
from mediatools.video.ffmpeg import ProbeInfo
from tests.tree_store import filled_tree


class FakeDirs:
    def __init__(self, docs: list[MediaDirIndexDoc]):
        self.docs = {d.path_str: d for d in docs}

    async def find_by_path(self, path: Path) -> MediaDirIndexDoc | None:
        return self.docs.get(str(path))

    async def find_by_path_prefix(self, prefix: Path) -> list[MediaDirIndexDoc]:
        return [d for p, d in self.docs.items() if path_prefix_regex(prefix).match(p)]

    async def directory_sizes(self, prefix: Path) -> list[DirectorySizeRow]:
        return [
            DirectorySizeRow(
                path_str=d.path_str,
                bytes=sum(f.stat.size for g in (d.video_files, d.image_files, d.other_files) for f in g.values()),
                num_videos=len(d.video_files), num_images=len(d.image_files), num_other=len(d.other_files),
                num_subdirs=len(d.subpaths),
            )
            for d in await self.find_by_path_prefix(prefix)
        ]


class FakeVideos:
    def __init__(self, docs: list[VideoIndexDoc]):
        self.docs = {d.file_hash: d for d in docs}

    async def find_by_hash(self, file_hash: str) -> VideoIndexDoc:
        try:
            return self.docs[file_hash]
        except KeyError:
            raise VideoFileNotFoundError(file_hash)

    async def durations(self, file_hashes) -> dict[str, float]:
        return {h: self.docs[h].probe.duration for h in file_hashes if h in self.docs}

    async def find_many(self, file_hashes, with_cues: bool = False) -> dict[str, VideoIndexDoc]:
        return {h: self.docs[h] for h in file_hashes if h in self.docs}


class FakeFavorites:
    def __init__(self) -> None:
        self.hashes: list[str] = []

    async def add(self, file_hash: str) -> None:
        if file_hash not in self.hashes:
            self.hashes.insert(0, file_hash)

    async def remove(self, file_hash: str) -> None:
        if file_hash in self.hashes:
            self.hashes.remove(file_hash)

    async def among(self, file_hashes) -> set[str]:
        return set(file_hashes) & set(self.hashes)

    async def list_all(self) -> list[str]:
        return list(self.hashes)


def _probe(path: Path, duration: float) -> ProbeInfo:
    subtitle_streams = [{
        "index": 2,
        "codec_type": "subtitle",
        "codec_name": "mov_text",
        "tags": {"language": "en", "title": "English"},
        "disposition": {"default": 1, "forced": 0},
    }] if path.name == "long_video.mp4" else []
    return ProbeInfo(
        fname=str(path), nb_streams=1, nb_programs=0, format_name="mp4", format_long_name="MP4",
        start_time="0", bit_rate=None, dur=str(duration), size=path.stat().st_size, probe_score=100,
        tags={"creation_time": "2024-05-01T12:30:00"}, video_streams=[], audio_streams=[],
        other_streams=subtitle_streams,
    )


@pytest.fixture
def media_root(tmp_path: Path) -> Path:
    root = tmp_path / "media"
    (root / "trip").mkdir(parents=True)
    (root / "long_video.mp4").write_bytes(b"0123456789" * 100)
    (root / "short_clip.mp4").write_bytes(b"clip")
    (root / "photo.jpg").write_bytes(b"jpg")
    (root / "trip" / "beach.mp4").write_bytes(b"beach")
    (tmp_path / "secret.txt").write_text("outside root")
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    (thumbs / "hash_long.gif").write_bytes(b"GIF89a")
    (thumbs / "hash_beach.gif").write_bytes(b"GIF89a")
    return root


@pytest.fixture
def favorites() -> FakeFavorites:
    return FakeFavorites()


@pytest.fixture
def folder_favorites() -> FakeFavorites:
    return FakeFavorites()


@pytest.fixture
def dirs(media_root: Path) -> FakeDirs:
    root = media_root
    stat = FileStatResult.read_from_path
    vids = {
        "long_video.mp4": ("hash_long", 120.0),
        "short_clip.mp4": ("hash_short", 3.0),
        "missing.mp4": ("hash_missing", 1.0),
    }
    root_doc = MediaDirIndexDoc(
        path_str=str(root),
        subpaths={"trip": str(root / "trip")},
        video_files={
            name: IndexVideoFile(path_str=str(root / name), stat=stat(root / "short_clip.mp4"), file_hash=h)
            for name, (h, _) in vids.items()
        },
        image_files={"photo.jpg": IndexImageFile(path_str=str(root / "photo.jpg"), stat=stat(root / "photo.jpg"), res=(400, 200))},
        other_files={},
    )
    trip_doc = MediaDirIndexDoc(
        path_str=str(root / "trip"),
        subpaths={},
        video_files={"beach.mp4": IndexVideoFile(path_str=str(root / "trip/beach.mp4"), stat=stat(root / "trip/beach.mp4"), file_hash="hash_beach")},
        image_files={},
        other_files={},
    )
    return FakeDirs([root_doc, trip_doc])


@pytest.fixture
def gallery(media_root: Path, dirs: FakeDirs, favorites: FakeFavorites, folder_favorites: FakeFavorites) -> GalleryService:
    root = media_root
    stat = FileStatResult.read_from_path
    vids = {"long_video.mp4": ("hash_long", 120.0), "short_clip.mp4": ("hash_short", 3.0)}
    video_docs = [
        VideoIndexDoc(path_str=str(root / name), file_hash=h, probe=_probe(root / name, dur), stat=stat(root / name))
        for name, (h, dur) in vids.items()
    ]
    beach = root / "trip" / "beach.mp4"
    video_docs.append(VideoIndexDoc(
        path_str=str(beach), file_hash="hash_beach", probe=_probe(beach, 7.5), stat=stat(beach),
    ))
    libraries = Libraries.of(media=root)
    return GalleryService(
        libraries=libraries,
        settings=LiveSettings(SiteSettings(thumb_path=root.parent / "thumbs", max_clip_duration=10.0)),
        tree=filled_tree(libraries, list(dirs.docs.values())),
        videos=FakeVideos(video_docs),
        favorites=favorites,
        favorite_folders=folder_favorites,
    )


@pytest.fixture
def browser(gallery: GalleryService, dirs: FakeDirs) -> BrowserService:
    return BrowserService(libraries=gallery.libraries, dirs=dirs)  # type: ignore[arg-type]


@pytest.fixture
def client(
    gallery: GalleryService, browser: BrowserService, favorites: FakeFavorites, folder_favorites: FakeFavorites,
) -> TestClient:
    app = create_app()
    app.dependency_overrides[refresh_shared_state] = lambda: None
    app.dependency_overrides[get_gallery] = lambda: gallery
    app.dependency_overrides[get_favorites] = lambda: FavoriteService(favorites, gallery.videos)
    app.dependency_overrides[get_folder_favorites] = lambda: FolderFavoriteService(
        gallery.libraries, folder_favorites, gallery.tree,
    )
    app.dependency_overrides[get_browser] = lambda: browser
    app.dependency_overrides[get_gallery_tree] = lambda: gallery.tree
    app.dependency_overrides[get_disk_layout] = lambda: DiskLayoutService(gallery.libraries, gallery.tree)
    app.dependency_overrides[get_picker] = lambda: FolderPicker(gallery.libraries, gallery.settings)
    app.dependency_overrides[get_renderer] = lambda: PageRenderer()
    return TestClient(app)  # not entered as a context manager, so lifespan (MongoDB) is skipped


# ---------------------------------------------------------------------------
# Application layer
# ---------------------------------------------------------------------------

def test_browser_tree_rolls_up_sizes(browser: BrowserService):
    tree = asyncio.run(browser.tree())
    by_path = {f.path: f for f in tree.folders}
    # root: three video entries (4 bytes each) + photo.jpg (3); trip: beach.mp4 (5)
    assert tree.total_size == 20
    root = by_path["media"]
    assert (root.size, root.direct_size, root.percent, root.files, root.parent) == (20, 15, 100.0, 5, ".")
    assert (by_path["."].size, by_path["."].direct_size, by_path["."].files) == (20, 0, 5)
    assert (by_path["media/trip"].size, by_path["media/trip"].percent, by_path["media/trip"].parent) == (5, 25.0, "media")
    assert by_path["."].parent is None


def test_browser_tree_skips_unindexed_gaps(tmp_path: Path):
    def doc(p: Path) -> MediaDirIndexDoc:
        return MediaDirIndexDoc(path_str=str(p), subpaths={}, video_files={}, image_files={}, other_files={})

    root = tmp_path / "lib"
    fake = FakeDirs([doc(root), doc(root / "x" / "y"), doc(tmp_path / "library2")])
    tree = asyncio.run(BrowserService(libraries=Libraries.of(lib=root), dirs=fake).tree())  # type: ignore[arg-type]
    assert {f.path: f.parent for f in tree.folders} == {".": None, "lib": ".", "lib/x/y": "lib"}
    assert tree.total_size == 0 and all(f.percent == 0 for f in tree.folders)


def test_browser_files(browser: BrowserService):
    listing = asyncio.run(browser.files("media"))
    assert [(f.name, f.kind) for f in listing.files] == [
        ("long_video.mp4", "video"), ("missing.mp4", "video"), ("photo.jpg", "image"), ("short_clip.mp4", "video"),
    ]
    assert asyncio.run(browser.files("media/trip")).files[0].path == "media/trip/beach.mp4"
    with pytest.raises(DirectoryNotIndexedError):
        asyncio.run(browser.files("media/nope"))
    with pytest.raises(PathOutsideRootError):
        asyncio.run(browser.files(".."))


def test_directory_page_splits_videos_and_clips(gallery: GalleryService):
    page = asyncio.run(gallery.directory_page("media"))
    assert page.page_path_rel == "media"
    assert [v.vid_path_rel for v in page.vids] == ["media/long_video.mp4"]
    assert [v.vid_path_rel for v in page.clips] == ["media/short_clip.mp4"]
    assert page.num_vids == 3  # missing video doc is skipped in lists but still counted
    assert page.vids[0].thumb_exists and not page.clips[0].thumb_exists
    assert page.vids[0].created == "2024-05-01 12:30:00"
    assert page.images[0].aspect == 2.0
    assert [s.page_path_rel for s in page.subpages] == ["media/trip"]
    assert page.subpages[0].subfolder_thumbs_all == ["hash_beach"]
    assert page.subpages[0].num_vids == 1
    assert page.subpages[0].num_imgs == 0
    assert page.subpages[0].num_other == 0
    assert page.subpages[0].total_size == 5
    assert page.subpages[0].total_duration == 7.5


def test_directory_page_can_flatten_all_descendants(
    gallery: GalleryService, media_root: Path,
):
    beach = media_root / "trip" / "beach.mp4"
    gallery.videos.docs["hash_beach"] = VideoIndexDoc(  # type: ignore[attr-defined]
        path_str=str(beach), file_hash="hash_beach", probe=_probe(beach, 7.5),
        stat=FileStatResult.read_from_path(beach),
    )

    page = asyncio.run(gallery.directory_page("media", flatten=True))

    assert page.flattened
    assert [v.vid_path_rel for v in page.vids] == ["media/long_video.mp4"]
    assert [v.vid_path_rel for v in page.clips] == [
        "media/trip/beach.mp4", "media/short_clip.mp4",
    ]
    assert [image.img_path_rel for image in page.images] == ["media/photo.jpg"]
    assert page.subpages == []
    assert page.num_vids == 4
    assert page.num_imgs == 1
    assert page.num_subpages == 0
    assert not asyncio.run(gallery.directory_page("media")).flattened
    top = asyncio.run(gallery.directory_page(".", flatten=True))
    assert top.flattened and top.page_path_rel == "."
    assert {video.vid_path_rel for video in top.vids + top.clips} == {
        "media/long_video.mp4", "media/short_clip.mp4", "media/trip/beach.mp4",
    }


def test_subdirectory_summary_counts_files_recursively(tmp_path: Path):
    root = tmp_path / "library"
    child = root / "folder"
    grandchild = child / "nested"
    grandchild.mkdir(parents=True)
    (grandchild / "video.mp4").write_bytes(b"video")
    (grandchild / "image.jpg").write_bytes(b"image")
    (grandchild / "notes.txt").write_text("notes")
    root_doc = MediaDirIndexDoc(
        path_str=str(root), subpaths={"folder": str(child)},
        video_files={}, image_files={}, other_files={},
    )
    child_doc = MediaDirIndexDoc(
        path_str=str(child), subpaths={"nested": str(grandchild)},
        video_files={}, image_files={}, other_files={},
    )
    grandchild_doc = MediaDirIndexDoc(
        path_str=str(grandchild), subpaths={},
        video_files={"video.mp4": IndexVideoFile(
            path_str=str(grandchild / "video.mp4"),
            stat=FileStatResult.read_from_path(grandchild / "video.mp4"),
            file_hash="nested-video",
        )},
        image_files={"image.jpg": IndexImageFile(
            path_str=str(grandchild / "image.jpg"),
            stat=FileStatResult.read_from_path(grandchild / "image.jpg"),
            res=(10, 10),
        )},
        other_files={"notes.txt": IndexOtherFile(
            path_str=str(grandchild / "notes.txt"),
            stat=FileStatResult.read_from_path(grandchild / "notes.txt"),
        )},
    )
    libraries = Libraries.of(library=root)
    service = GalleryService(
        libraries=libraries,
        settings=LiveSettings(SiteSettings(thumb_path=tmp_path / "thumbs")),
        tree=filled_tree(libraries, [root_doc, child_doc, grandchild_doc]),
        videos=FakeVideos([VideoIndexDoc(
            path_str=str(grandchild / "video.mp4"),
            file_hash="nested-video",
            probe=_probe(grandchild / "video.mp4", 12.5),
            stat=FileStatResult.read_from_path(grandchild / "video.mp4"),
        )]),
        favorites=FakeFavorites(),
        favorite_folders=FakeFavorites(),
    )

    summary = asyncio.run(service.directory_page("library")).subpages[0]
    assert (summary.num_vids, summary.num_imgs, summary.num_other) == (1, 1, 1)
    assert (summary.total_size, summary.total_duration) == (15, 12.5)


def test_directory_page_not_indexed(gallery: GalleryService):
    with pytest.raises(DirectoryNotIndexedError):
        asyncio.run(gallery.directory_page("media/nope"))


@pytest.mark.parametrize("rel", ["../secret.txt", "media/trip/../../secret.txt", "/etc/passwd"])
def test_paths_cannot_escape_root(gallery: GalleryService, rel: str):
    with pytest.raises(PathOutsideRootError):
        asyncio.run(gallery.media_file(rel))


@pytest.mark.parametrize("file_hash", ["..", "../x", "hash_short", "a.png"])
def test_thumbnail_rejects_invalid_or_missing(gallery: GalleryService, file_hash: str):
    with pytest.raises(MediaFileNotFoundError):
        gallery.thumbnail_file(file_hash)


def test_list_videos(gallery: GalleryService):
    assert sorted(asyncio.run(gallery.list_videos())) == sorted(["media/long_video.mp4", "media/short_clip.mp4", "media/missing.mp4", "media/trip/beach.mp4"])


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------

def test_root_redirects(client: TestClient):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/page/"


def test_folder_picker_endpoints(client: TestClient, media_root: Path):
    assert client.get("/api/fs/roots").json() == [{"scope": "gallery", "path": str(media_root), "name": "media"}]
    listing = client.get("/api/fs/dirs", params={"scope": "gallery"}).json()
    assert listing["rel"] == "media" and [d["name"] for d in listing["dirs"]] == ["trip"] and listing["videos"] == []
    trip = client.get("/api/fs/dirs", params={"scope": "gallery", "path": str(media_root / "trip"), "videos": "true"}).json()
    assert trip["videos"] and all(v["rel"].startswith("media/trip/") for v in trip["videos"])
    assert client.get("/api/fs/dirs", params={"scope": "gallery", "path": str(media_root.parent)}).status_code == 404
    assert client.get("/api/fs/dirs", params={"scope": "source"}).status_code == 422


def test_browse_endpoints(client: TestClient):
    assert "text/html" in client.get("/browse").headers["content-type"]
    tree = client.get("/api/browse/tree").json()
    assert tree["total_size"] == 20 and {f["path"] for f in tree["folders"]} == {".", "media", "media/trip"}
    files = client.get("/api/browse/files", params={"path": "media/trip"}).json()
    assert files == {"path": "media/trip", "files": [files["files"][0]]} and files["files"][0]["name"] == "beach.mp4"
    assert client.get("/api/browse/files", params={"path": "media/nope"}).status_code == 404
    assert client.get("/api/browse/files", params={"path": "../.."}).status_code == 404


@pytest.mark.parametrize("url", ["/page/", "/page/media", "/page/media/trip", "/reel/", "/reel/media/trip"])
def test_html_pages_render(client: TestClient, url: str):
    r = client.get(url)
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]


def test_video_players_offer_the_same_playback_speed_steps(client: TestClient):
    expected = ["0.015625", "0.03125", "0.0625", "0.125", "0.25", "0.5", "1", "1.5", "2", "3", "4", "5", "8", "10"]
    for url in ("/page/media", "/playlists"):
        html = client.get(url).text
        select = html.split('id="speedSelect"', 1)[1].split("</select>", 1)[0]
        assert re.findall(r'<option value="([^"]+)"', select) == expected


def test_gallery_cards_carry_what_the_timeline_places_them_by(client: TestClient, gallery: GalleryService):
    html = client.get("/page/media").text
    assert 'id="timelineView"' in html and 'data-mode="timeline"' in html and "/static/timeline.js" in html
    # A creation time without a zone is UTC, whatever the time zone of the server.
    assert html.count('data-created-ts="1714566600.0"') == 2
    assert 'data-video-duration="120.0"' in html
    assert 'data-total-duration="7.5" data-total-size="5"' in html

    gallery.videos.docs["hash_long"].probe.tags.pop("creation_time")  # type: ignore[attr-defined]
    assert 'data-created-ts=""' in client.get("/page/media").text


@pytest.mark.parametrize("url", ["/admin", "/browse", "/jobs", "/studio", "/telemetry", "/upload"])
def test_primary_navigation_includes_jobs(client: TestClient, url: str):
    assert 'href="/jobs"' in client.get(url).text


@pytest.mark.parametrize("url", ["/page/media", "/admin", "/browse", "/upload"])
def test_pages_that_start_jobs_show_them_in_place(client: TestClient, url: str):
    html = client.get(url).text
    assert "/static/jobspanel.js" in html and "JobsPanel.mount(" in html and "JobsPanel.watch" in html
    assert "/jobs?path=" not in html


def test_admin_contains_particle_cache_controls(client: TestClient):
    admin = client.get("/admin").text
    assert "Particle simulation cache folder" in admin
    assert 'id="clearFlowCache"' in admin

    form = client.get("/static/jobform.js").text
    assert "Particle simulation" in form
    assert 'id="jf-fCacheEnabled">' in form  # keeping the cache is opt-in


def test_clear_particle_cache_api_rejects_active_jobs():
    admin = SimpleNamespace(clear_flow_cache=AsyncMock(
        return_value=FlowCacheClearView(path="/cache", files=3, directories=1, bytes=100)
    ))
    jobs = SimpleNamespace(list=AsyncMock(return_value=SimpleNamespace(total=0)))
    app = create_app()
    app.dependency_overrides[refresh_shared_state] = lambda: None
    app.dependency_overrides[get_settings_admin] = lambda: admin
    app.dependency_overrides[get_media_jobs] = lambda: jobs
    test_client = TestClient(app)

    response = test_client.delete("/api/settings/flow-cache")
    assert response.status_code == 200
    assert response.json()["files"] == 3
    assert admin.clear_flow_cache.await_count == 1
    assert jobs.list.await_count == 2

    jobs.list = AsyncMock(return_value=SimpleNamespace(total=1))
    response = test_client.delete("/api/settings/flow-cache")
    assert response.status_code == 409
    assert admin.clear_flow_cache.await_count == 1


def test_gallery_page_contains_media(client: TestClient):
    html = client.get("/page/media").text
    assert "/video/media/long_video.mp4" in html
    assert "/file/media/photo.jpg" in html
    assert 'data-has-subtitles="true"' in html
    assert 'data-has-subtitles="false"' in html
    assert 'id="transcriptBtn"' in html
    assert 'id="transcriptPanel"' in html
    assert 'id="copyTranscriptText"' in html and 'id="copyTranscriptTimed"' in html
    assert 'id="subtitleToggleBtn"' in html
    form = client.get("/static/jobform.js").text
    assert 'id="jf-overwriteSubtitles"' in form
    assert 'id="jf-tEmbed">' in form  # changing the video files is opt-in


def test_gallery_reports_database_subtitles_without_probe_streams(
    gallery: GalleryService,
):
    document = gallery.videos.docs["hash_long"].model_copy(
        update={
            "probe": gallery.videos.docs["hash_long"].probe.model_copy(
                update={"other_streams": []}
            ),
            "subtitles_indexed": False,
            "subtitle_tracks": [
                SubtitleTrack(
                    index=7,
                    title="Mongo transcript",
                    language="en",
                    codec="stored",
                    is_default=True,
                    is_forced=False,
                    cues=[{"start": 0.0, "end": 1.0, "text": "From Mongo"}],
                )
            ],
        }
    )
    gallery.videos.docs["hash_long"] = document
    real_hash = index_hash_func(gallery.libraries.resolve("media/long_video.mp4"))
    gallery.videos.docs[real_hash] = document.model_copy(update={"file_hash": real_hash})

    page = asyncio.run(gallery.directory_page("media"))
    video = next(video for video in page.vids if video.file_name == "long_video.mp4")

    assert not document.probe.other_streams
    assert video.has_subtitles is True
    assert asyncio.run(gallery.indexed_subtitle_tracks("media/long_video.mp4")) == [
        document.subtitle_tracks[0]
    ]


def test_page_not_found(client: TestClient):
    r = client.get("/page/media/does/not/exist")
    assert r.status_code == 404
    assert r.json() == {"detail": "Page not found: media/does/not/exist"}


def test_file_traversal_blocked(client: TestClient):
    r = client.get("/file/media/..%2F..%2Fsecret.txt")
    assert r.status_code == 404
    assert "outside root" not in r.text


def test_video_range_request(client: TestClient):
    r = client.get("/video/media/long_video.mp4", headers={"Range": "bytes=10-19"})
    assert r.status_code == 206
    assert r.content == b"0123456789"
    assert r.headers["content-type"] == "video/mp4"
    assert r.headers["content-range"] == "bytes 10-19/1000"


def test_video_full_and_unsatisfiable(client: TestClient):
    assert client.get("/video/media/long_video.mp4").content == b"0123456789" * 100
    assert client.get("/video/media/long_video.mp4", headers={"Range": "bytes=5000-"}).status_code == 416


def test_subtitle_endpoint_returns_webvtt(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "apps.api.routers.media._subtitle_tracks",
        lambda video: [
            SubtitleTrack(
                index=2,
                title="English",
                language="en",
                codec="mov_text",
                is_default=True,
                is_forced=False,
            ),
            SubtitleTrack(
                index=3,
                title="Mediatools Whisper transcription (base)",
                language="en",
                codec="mov_text",
                is_default=False,
                is_forced=False,
            ),
        ],
    )

    async def extract(video: Path, stream_index: int) -> str:
        assert video.name == "long_video.mp4"
        assert stream_index == 3
        return "WEBVTT\n\n00:00.000 --> 00:01.000\nTranscription\n"

    monkeypatch.setattr("apps.api.routers.media._extract_webvtt", extract)
    response = client.get("/subtitles/media/long_video.mp4")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/vtt")
    assert response.headers["cache-control"] == "no-store"
    assert "Transcription" in response.text


def test_subtitle_tracks_endpoint_lists_embedded_tracks(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    track = SubtitleTrack(
        index=4,
        title="English captions",
        language="en",
        codec="mov_text",
        is_default=True,
        is_forced=False,
    )
    monkeypatch.setattr(
        "apps.api.routers.media._subtitle_tracks",
        lambda video: [track],
    )

    response = client.get("/api/subtitle-tracks/media/long_video.mp4")

    assert response.status_code == 200
    assert response.json()["items"] == [track.model_dump()]


def test_subtitle_endpoints_prefer_indexed_mongodb_data(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    track = SubtitleTrack(
        index=6,
        title="Indexed captions",
        language="en",
        codec="mov_text",
        is_default=True,
        is_forced=False,
        cues=[{"start": 0.0, "end": 1.25, "text": "Stored in MongoDB"}],
        webvtt=None,
    )

    async def indexed(self: GalleryService, rel_path: str):
        assert rel_path == "media/long_video.mp4"
        return [track]

    async def unexpected_live_extract(video: Path, stream_index: int) -> str:
        raise AssertionError("indexed subtitles should not invoke live ffmpeg")

    monkeypatch.setattr(GalleryService, "indexed_subtitle_tracks", indexed)
    monkeypatch.setattr("apps.api.routers.media._extract_webvtt", unexpected_live_extract)
    monkeypatch.setattr(
        "apps.api.routers.media._subtitle_tracks",
        lambda video: (_ for _ in ()).throw(
            AssertionError("indexed subtitles should not probe the video")
        ),
    )

    listing = client.get("/api/subtitle-tracks/media/long_video.mp4")
    assert listing.status_code == 200
    assert listing.json()["items"][0]["cues"][0]["text"] == "Stored in MongoDB"
    subtitle = client.get("/subtitles/media/long_video.mp4?stream=6")
    assert subtitle.status_code == 200
    assert "Stored in MongoDB" in subtitle.text
    assert "00:00:00.000 --> 00:00:01.250" in subtitle.text


def _track(title: str, *lines: str, is_default: bool = False) -> SubtitleTrack:
    return SubtitleTrack(
        index=2, title=title, language="en", codec="mov_text", is_default=is_default, is_forced=False,
        cues=[SubtitleCue(start=n, end=n + 1, text=line) for n, line in enumerate(lines)],
    )


def test_combined_transcripts(client: TestClient, gallery: GalleryService, media_root: Path):
    beach = media_root / "trip/beach.mp4"
    docs = gallery.videos.docs
    docs["hash_long"] = docs["hash_long"].model_copy(update={
        "subtitle_tracks": [_track("English", "Embedded", is_default=True)],
        "whisper_track": _track("Mediatools Whisper transcription (turbo)", "First\nline", "Second line"),
    })
    docs["hash_beach"] = VideoIndexDoc(
        path_str=str(beach), file_hash="hash_beach", probe=_probe(beach, 7.5),
        stat=FileStatResult.read_from_path(beach),
        subtitle_tracks=[_track("Empty"), _track("English", "Waves")],
    )
    long = "=== media/long_video.mp4 ===\n\nFirst line\nSecond line\n"
    waves = "=== media/trip/beach.mp4 ===\n\nWaves\n"

    # A folder includes its subfolders, and says which videos have no transcript.
    folder = client.post("/api/transcripts", json={"paths": ["media"]}).json()
    assert folder == {
        "text": f"{long}\n\n{waves}", "num_videos": 2,
        "without_transcript": ["media/missing.mp4", "media/short_clip.mp4"],
    }
    # A selection keeps its order, without repeating a video that is also in a selected folder.
    selection = client.post(
        "/api/transcripts", json={"paths": ["media/trip", "media/long_video.mp4", "media/trip/beach.mp4", "media/gone.mp4"]},
    ).json()
    assert selection == {"text": f"{waves}\n\n{long}", "num_videos": 2, "without_transcript": ["media/gone.mp4"]}

    assert client.post("/api/transcripts", json={"paths": ["../secret.txt"]}).status_code == 404
    assert client.post("/api/transcripts", json={"paths": []}).status_code == 422


def test_subtitle_endpoint_missing_track(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("apps.api.routers.media._subtitle_tracks", lambda video: [])
    response = client.get("/subtitles/media/long_video.mp4")
    assert response.status_code == 404


def test_subtitle_endpoint_rejects_unknown_stream(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "apps.api.routers.media._subtitle_tracks",
        lambda video: [SubtitleTrack(
            index=2,
            title="English",
            language="en",
            codec="mov_text",
            is_default=True,
            is_forced=False,
        )],
    )
    response = client.get("/subtitles/media/long_video.mp4?stream=99")
    assert response.status_code == 404


def test_thumb(client: TestClient):
    assert client.get("/thumb/hash_long.gif").content == b"GIF89a"
    assert client.get("/thumb/hash_short.gif").status_code == 404


def test_regenerated_thumb_replaces_the_one_in_the_browser_cache(client: TestClient, gallery: GalleryService):
    first = client.get("/thumb/hash_long.gif")
    assert first.headers["cache-control"] == "no-cache"
    cached = {"If-None-Match": first.headers["etag"]}
    unchanged = client.get("/thumb/hash_long.gif", headers=cached)
    assert (unchanged.status_code, unchanged.content) == (304, b"")
    gallery.thumbnail_file("hash_long").write_bytes(b"GIF89a, regenerated")
    assert client.get("/thumb/hash_long.gif", headers=cached).content == b"GIF89a, regenerated"


def test_plaintext_listings(client: TestClient):
    assert set(client.get("/list_directories").text.splitlines()) == {"media", "media/trip"}
    assert "media/trip/beach.mp4" in client.get("/list_videos").text.splitlines()


# ---------------------------------------------------------------------------
# Favorites
# ---------------------------------------------------------------------------

def test_favorite_videos_sort_first_and_survive_a_move(tmp_path: Path, favorites: FakeFavorites):
    stat = FileStatResult.read_from_path
    names = ["a.mp4", "b.mp4"]

    def service(root: Path) -> GalleryService:
        root.mkdir(exist_ok=True)
        for n in names:
            (root / n).write_bytes(b"x")
        doc = MediaDirIndexDoc(
            path_str=str(root), subpaths={},
            video_files={n: IndexVideoFile(path_str=str(root / n), stat=stat(root / n), file_hash=f"h_{n[0]}") for n in names},
            image_files={}, other_files={},
        )
        videos = FakeVideos([
            VideoIndexDoc(path_str=str(root / n), file_hash=f"h_{n[0]}", probe=_probe(root / n, 1.0), stat=stat(root / n))
            for n in names
        ])
        libraries = Libraries.of(lib=root)
        return GalleryService(libraries=libraries, settings=LiveSettings(SiteSettings(thumb_path=tmp_path, max_clip_duration=10.0)),
                              tree=filled_tree(libraries, [doc]), videos=videos, favorites=favorites, favorite_folders=FakeFavorites())

    old = service(tmp_path / "old")
    page = asyncio.run(old.directory_page("lib"))
    assert [c.vid_path_rel for c in page.clips] == ["lib/a.mp4", "lib/b.mp4"]

    asyncio.run(FavoriteService(favorites, old.videos).add("h_b"))
    page = asyncio.run(old.directory_page("lib"))
    assert [(c.vid_path_rel, c.is_favorite) for c in page.clips] == [("lib/b.mp4", True), ("lib/a.mp4", False)]

    # Same content under a different root: the star follows the hash, not the path.
    page = asyncio.run(service(tmp_path / "new").directory_page("lib"))
    assert [(c.vid_path_rel, c.is_favorite) for c in page.clips] == [("lib/b.mp4", True), ("lib/a.mp4", False)]


def test_favorite_endpoints(client: TestClient):
    r = client.put("/api/favorites/hash_short")
    assert r.status_code == 200 and r.json() == {"file_hash": "hash_short", "is_favorite": True}
    assert client.put("/api/favorites/hash_short").status_code == 200  # idempotent
    client.put("/api/favorites/hash_long")
    assert client.get("/api/favorites").json() == {"paths": ["hash_long", "hash_short"]}
    assert [v["is_favorite"] for v in client.get("/api/directory/media").json()["vids"]] == [True]
    assert "is_favorite" not in client.get("/api/directory/media").json()["images"][0]

    r = client.delete("/api/favorites/hash_long")
    assert r.json() == {"file_hash": "hash_long", "is_favorite": False}
    assert client.get("/api/favorites").json() == {"paths": ["hash_short"]}


def test_favorite_unknown_video_rejected_but_stale_favorite_removable(client: TestClient, favorites: FakeFavorites):
    assert client.put("/api/favorites/hash_nope").status_code == 404
    assert client.put("/api/favorites/..").status_code in (404, 405)
    assert favorites.hashes == []

    favorites.hashes.append("hash_gone")  # video no longer in the index
    assert client.delete("/api/favorites/hash_gone").status_code == 200
    assert favorites.hashes == []


def test_gallery_page_renders_favorite_state(client: TestClient):
    client.put("/api/favorites/hash_long")
    html = client.get("/page/media").text
    assert 'data-favorite="true"' in html and 'data-favorite="false"' in html
    assert html.count('class="card-menu-btn"') == 3  # two videos and the `trip` folder, no menu on images


def test_flattened_gallery_page_and_sort_controls(
    client: TestClient, gallery: GalleryService, media_root: Path,
):
    beach = media_root / "trip" / "beach.mp4"
    gallery.videos.docs["hash_beach"] = VideoIndexDoc(  # type: ignore[attr-defined]
        path_str=str(beach), file_hash="hash_beach", probe=_probe(beach, 7.5),
        stat=FileStatResult.read_from_path(beach),
    )

    body = client.get("/api/directory/media", params={"flatten": "true"}).json()
    assert body["flattened"] is True
    assert body["subpages"] == []
    assert {
        video["vid_path_rel"] for video in body["vids"] + body["clips"]
    } == {"media/long_video.mp4", "media/short_clip.mp4", "media/trip/beach.mp4"}

    html = client.get("/page/media?flatten=1").text
    assert 'id="flattenToggleBtn" aria-pressed="true"' in html
    assert 'data-path="media/trip/beach.mp4"' in html
    assert 'data-type="folder"' not in html
    assert 'value="size-asc"' in html and 'value="size-desc"' in html
    assert 'value="created-asc"' in html and 'value="created-desc"' in html
    assert 'data-video-size="1000"' in html
    assert 'data-created-ts="1714566600.0"' in html
    assert "All subfolders included" in html
    assert "function toggleFlattenedView()" in html
    assert 'data-path="media/trip/beach.mp4"' in client.get("/page/?flatten=1").text


def test_stream_sources_are_recursive_with_durations(client: TestClient, gallery: GalleryService, media_root: Path):
    beach = media_root / "trip" / "beach.mp4"
    gallery.videos.docs["hash_beach"] = VideoIndexDoc(  # type: ignore[attr-defined]
        path_str=str(beach), file_hash="hash_beach", probe=_probe(beach, 7.5), stat=FileStatResult.read_from_path(beach),
    )
    r = client.get("/api/stream-sources/media")
    assert r.status_code == 200
    body = r.json()
    # missing.mp4 is skipped: it has no video index entry, so no duration.
    assert body["folder"] == "media"
    assert [(i["path"], i["duration"]) for i in body["items"]] == [
        ("media/long_video.mp4", 120.0), ("media/short_clip.mp4", 3.0), ("media/trip/beach.mp4", 7.5),
    ]
    assert body["total_duration"] == 130.5
    assert [i["path"] for i in client.get("/api/stream-sources/media/trip").json()["items"]] == ["media/trip/beach.mp4"]
    assert client.get("/api/stream-sources/media/nope").status_code == 404


def test_gallery_page_has_card_menus_and_jobs_viewer(client: TestClient):
    html = client.get("/page/media").text
    assert 'href="/jobs"' in html
    assert 'id="clipStream"' in html and "openClipStream(" in html
    assert html.count('class="card-menu-btn"') == 3  # two videos and the `trip` folder
    assert 'data-path="media/long_video.mp4"' in html and "JobsPanel.mount(" in html
    assert 'id="rescanDialog"' in html and "> Rescan<" in html
    assert 'id="rescanWhisper"' in html and 'id="rescanWhisperModel"' in html
    assert 'id="reelsOverlay"' in html and 'onclick="openReels()"' in html
    assert "> Upload here" in html and "/admin?dest=media#upload" in html
    assert 'id="playbackModeBtn"' in html and 'id="nextOrderBtn"' in html
    assert 'class="player-control-group player-mode-controls"' in html
    assert 'id="playPauseBtn"' in html and 'onclick="toggleVideoPlayback()"' in html
    assert "/static/video_seek.js" in html and "/static/video_seek.css" in html
    assert 'aria-label="Back 10 seconds"' in html and 'aria-label="Forward 10 seconds"' in html
    assert 'id="playbackModeBtn"' in html and html.count('class="nav-btn playback-mode-btn"') == 1
    assert html.count('class="nav-btn next-order-btn"') == 1
    assert "PLAYBACK_MODES = ['stop', 'loop', 'next']" in html
    assert "nextOrderBtn" in html and "orderButton.disabled = playbackMode !== 'next'" in html
    assert "autoplayCountdown" not in html and "Next video starting in" not in html
    assert "showAutoplayCountdown" not in html and "proceedToNextVideo" not in html
    assert "if (playbackMode !== 'next') return;" in html
    assert 'id="videoPlaylist"' not in html and "populatePlaylist(" not in html
    assert "video-card-menu" in html and "card-metadata" in html
    assert "renderTransformLibrary" in html and "Remove from gallery" in html
    assert "api/studio/graphs" in html and "api/studio/examples" not in html
    # Jobs start from a dialog over the page; nothing in it sends the user to the jobs page or a Reels page.
    assert "/static/jobform.js" in html and "JobForm.open(" in html
    assert "/jobs?" not in html and 'href="/reel/' not in html
    assert "/studio?graph=" not in html
    assert "Copy relative path" not in html  # labels are generated dynamically in the JS
    assert "Gallery path" in html and "File on disk" in html and "Index hash" in html
    assert "data-details=" in html and "absolute_path" in html

    jobs = client.get("/jobs").text
    assert 'href="/jobs" aria-current="page"' in jobs
    assert "/static/jobform.js" in jobs

    admin = client.get("/admin").text
    assert 'href="/jobs"' in admin
    assert 'data-tab="job-queue"' not in admin
    assert 'data-frame="/jobs?embed=admin"' not in admin
    assert 'data-tab="telemetry"' in admin


def test_reels_open_inside_gallery(client: TestClient):
    redirect = client.get("/reel/media/trip", follow_redirects=False)
    assert redirect.status_code in (302, 307)
    assert redirect.headers["location"] == "/page/media/trip?reels=1"
    embed = client.get("/reel/media?embed=gallery")
    assert embed.status_code == 200
    assert 'class="reels-feed"' in embed.text
    assert "/static/video_seek.js" in embed.text
    assert embed.text.count('class="reel-action-btn seek-btn"') == 4
    assert client.get("/reel/media?flatten=1", follow_redirects=False).headers["location"] == (
        "/page/media?reels=1&flatten=1"
    )


def test_favorite_folders_sort_first(tmp_path: Path):
    root = tmp_path / "lib"
    names = ["a", "b", "c"]
    (tmp_path / "file").write_text("x")
    stat = FileStatResult.read_from_path(tmp_path / "file")
    docs = [
        MediaDirIndexDoc(path_str=str(root / n), subpaths={}, video_files={}, image_files={},
                         other_files={"f.txt": IndexOtherFile(path_str=str(root / n / "f.txt"), stat=stat)})
        for n in names
    ]
    libraries, store = Libraries.of(lib=root), FakeFavorites()
    svc = GalleryService(libraries=libraries, settings=LiveSettings(SiteSettings(thumb_path=tmp_path, max_clip_duration=10.0)),
                         tree=filled_tree(libraries, docs), videos=FakeVideos([]), favorites=FakeFavorites(), favorite_folders=store)
    assert [s.page_path_rel for s in asyncio.run(svc.directory_page("lib")).subpages] == ["lib/a", "lib/b", "lib/c"]

    asyncio.run(FolderFavoriteService(svc.libraries, store, svc.tree).add("lib/c"))
    subpages = asyncio.run(svc.directory_page("lib")).subpages
    assert [(s.page_path_rel, s.is_favorite) for s in subpages] == [("lib/c", True), ("lib/a", False), ("lib/b", False)]


def test_favorite_folder_endpoints(client: TestClient, folder_favorites: FakeFavorites):
    r = client.put("/api/favorites/folders/media/trip")
    assert r.status_code == 200 and r.json() == {"path": "media/trip", "is_favorite": True}
    assert client.put("/api/favorites/folders/media/trip/").json()["path"] == "media/trip"  # normalised
    assert client.get("/api/favorites/folders").json() == {"paths": ["media/trip"]}
    assert client.get("/api/directory/media").json()["subpages"][0]["is_favorite"] is True
    assert 'data-type="folder" data-path="media/trip" data-favorite="true"' in client.get("/page/media").text

    assert client.delete("/api/favorites/folders/media/trip").json() == {"path": "media/trip", "is_favorite": False}
    assert folder_favorites.hashes == []


def test_favorite_folder_rejects_unknown_and_outside_paths(client: TestClient, folder_favorites: FakeFavorites):
    assert client.put("/api/favorites/folders/media/nope").status_code == 404
    assert client.put("/api/favorites/folders/..%2F..").status_code == 404
    assert client.delete("/api/favorites/folders/..%2F..").status_code == 404
    assert folder_favorites.hashes == []

    folder_favorites.hashes.append("media/gone")  # folder no longer in the index
    assert client.delete("/api/favorites/folders/media/gone").status_code == 200
    assert folder_favorites.hashes == []


def test_rearranging_the_gallery_over_http(client: TestClient, media_root: Path):
    before = sorted(p.name for p in media_root.rglob("*"))
    sdk = GalleryClient(http_client=client)
    [moved] = sdk.move_items(["media/long_video.mp4"], "media/best")
    assert (moved.new_path, moved.renumbered) == ("media/best/long_video.mp4", False)
    assert sdk.rename_item("media/best/long_video.mp4", "beach day.mp4").new_path == "media/best/beach day.mp4"
    [video] = sdk.get_directory("media/best").vids
    assert (video.file_name, video.vid_title, video.disk_path) == ("beach day.mp4", "Beach Day", "media/long_video.mp4")
    assert client.get("/video/media/long_video.mp4").status_code == 404
    played = client.get("/video/media/best/beach day.mp4")
    assert played.content == (media_root / "long_video.mp4").read_bytes()
    # Another video can get this path, so only URLs that identify the content are kept by browsers.
    assert played.headers["cache-control"] == "no-cache"
    assert "max-age" in client.get("/video/media/best/beach day.mp4?v=hash_long").headers["cache-control"]
    assert client.get("/disk/media/long_video.mp4").status_code == 200
    to_gallery = client.get("/gallery-for/media/long_video.mp4", follow_redirects=False)
    assert to_gallery.headers["location"] == "/page/media/best"

    [removed] = sdk.remove_items(["media/best"])
    assert (removed.path, removed.files) == ("media/best", 1)
    assert client.get("/page/media/best").status_code == 404
    assert [i["id"] for i in client.get("/api/gallery/removed").json()["items"]] == [removed.id]
    assert sdk.restore_items([removed.id]) == ["media/best"]

    assert client.post("/api/gallery/folders", json={"path": "media/new/deep"}).json() == {"path": "media/new/deep"}
    listing = client.get("/api/gallery/folders", params={"path": "media"}).json()
    assert [f["name"] for f in listing["folders"]] == ["best", "new", "trip"] and listing["parent"] is None
    assert client.post("/api/gallery/folders", json={"path": "media/new"}).status_code == 409
    assert client.post("/api/gallery/move", json={"paths": ["media/nope"], "dest": "media"}).status_code == 404
    assert client.post("/api/gallery/remove", json={"paths": ["media"]}).status_code == 422
    plan = client.get("/api/layout").json()
    assert [(m["source"], m["target"]) for m in plan["moves"]] == [("media/long_video.mp4", "media/best/beach day.mp4")]
    assert client.get("/layout").status_code == 200
    assert sorted(p.name for p in media_root.rglob("*")) == before


# ---------------------------------------------------------------------------
# SDK <-> API contract
# ---------------------------------------------------------------------------

def test_sdk_matches_service(client: TestClient, gallery: GalleryService):
    sdk = GalleryClient(http_client=client)
    assert sdk.get_directory("media") == asyncio.run(gallery.directory_page("media"))
    assert sdk.get_directory("media/trip") == asyncio.run(gallery.directory_page("media/trip"))
    assert isinstance(sdk.get_directory(), DirectoryPage)
    assert sdk.get_directory("media", flatten=True) == asyncio.run(
        gallery.directory_page("media", flatten=True)
    )
    assert sorted(sdk.list_videos()) == sorted(asyncio.run(gallery.list_videos()))
    assert sorted(sdk.list_directories()) == sorted(asyncio.run(gallery.list_directories()))


def test_sdk_not_found(client: TestClient):
    with pytest.raises(DirectoryNotIndexedError, match="Page not found"):
        GalleryClient(http_client=client).get_directory("media/nope")
