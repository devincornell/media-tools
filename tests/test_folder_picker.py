from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from mediatools.application import (
    InvalidJobRequestError,
    Libraries,
    LiveSettings,
    MediaFileNotFoundError,
    PathOutsideRootError,
)
from mediatools.application.folder_picker import FolderPicker
from mediatools.application.media_jobs import fileops
from mediatools.index_db import SiteSettings

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="permission checks are meaningless as root")


@pytest.fixture
def layout(tmp_path: Path) -> dict[str, Path]:
    gallery, incoming, outside = tmp_path / "gallery", tmp_path / "incoming", tmp_path / "outside"
    for d in (gallery / "trips" / "italy", gallery / ".hidden", incoming / "batch" / "sub", incoming / "locked" / "inner", outside):
        d.mkdir(parents=True)
    (gallery / "trips" / "a.mp4").write_bytes(b"x")
    (incoming / "batch" / "f1").write_bytes(b"1")
    (incoming / "batch" / "f2").write_bytes(b"2")
    (incoming / "escape").symlink_to(outside)
    (incoming / "locked").chmod(0o555)
    yield {"gallery": gallery, "incoming": incoming, "outside": outside}
    (incoming / "locked").chmod(0o755)


def listing(picker: FolderPicker, scope: str, path: str | None = None):  # type: ignore[no-untyped-def]
    return asyncio.run(picker.list(scope, path))  # type: ignore[arg-type]


def test_gallery_scope(layout: dict[str, Path]):
    picker = FolderPicker(Libraries.of(gallery=layout["gallery"]), LiveSettings(SiteSettings(copy_source_roots=(layout["incoming"],))))
    root = listing(picker, "gallery")
    assert root.path == str(layout["gallery"]) and root.parent is None and root.rel == "gallery"
    assert [d.name for d in root.dirs] == [".hidden", "trips"]
    trips = next(d for d in root.dirs if d.name == "trips")
    assert (trips.rel, trips.num_files, trips.has_subdirs, trips.writable) == ("gallery/trips", 1, True, True)
    italy = listing(picker, "gallery", str(layout["gallery"] / "trips" / "italy"))
    assert italy.parent == str(layout["gallery"] / "trips") and italy.rel == "gallery/trips/italy"


def test_source_scope_follows_symlinks_and_reports_permissions(layout: dict[str, Path]):
    (layout["outside"] / "real_sub").mkdir()
    (layout["outside"] / "real_file").write_bytes(b"x")
    picker = FolderPicker(Libraries.of(gallery=layout["gallery"]), LiveSettings(SiteSettings(copy_source_roots=(layout["incoming"],))))
    src = listing(picker, "source")
    by_name = {d.name: d for d in src.dirs}
    assert set(by_name) == {"batch", "locked", "escape"}
    assert by_name["batch"].rel is None and by_name["batch"].num_files == 2 and not by_name["batch"].is_symlink
    assert by_name["locked"].writable is False and by_name["locked"].readable is True
    link = by_name["escape"]
    assert (link.is_symlink, link.link_target, link.num_files, link.has_subdirs) == (True, str(layout["outside"]), 1, True)

    inside = listing(picker, "source", link.path)  # navigate through the link
    assert inside.path == str(layout["incoming"] / "escape") and inside.parent == str(layout["incoming"])
    assert [d.name for d in inside.dirs] == ["real_sub"]
    assert listing(picker, "source", inside.dirs[0].path).parent == inside.path


def test_paths_outside_roots_are_rejected(layout: dict[str, Path]):
    picker = FolderPicker(Libraries.of(gallery=layout["gallery"]), LiveSettings(SiteSettings(copy_source_roots=(layout["incoming"],))))
    for scope, path in [("gallery", str(layout["incoming"])), ("source", str(layout["outside"])),
                        ("gallery", str(layout["gallery"] / "..")),
                        ("source", str(layout["incoming"] / "escape" / ".." / ".."))]:
        with pytest.raises(PathOutsideRootError):
            listing(picker, scope, path)
    with pytest.raises(MediaFileNotFoundError):
        listing(picker, "gallery", str(layout["gallery"] / "nope"))
    with pytest.raises(InvalidJobRequestError):
        listing(FolderPicker(Libraries.of(gallery=layout["gallery"]), LiveSettings()), "source")


def test_unwritable_dirs_and_message(layout: dict[str, Path]):
    incoming = layout["incoming"]
    assert fileops.unwritable_dirs(incoming / "batch") == []
    blocked = fileops.unwritable_dirs(incoming)
    assert blocked == [incoming / "locked"]
    msg = fileops.permission_message(incoming, blocked)
    assert "can't delete files in 1 source folder" in msg and f"sudo chown -R {fileops.user_name(os.getuid())} '{incoming}'" in msg


def test_lists_videos_only_when_requested(layout: dict[str, Path]):
    (layout["gallery"] / "trips" / "B.MOV").write_bytes(b"yy")
    (layout["gallery"] / "trips" / "notes.txt").write_bytes(b"z")
    picker = FolderPicker(Libraries.of(gallery=layout["gallery"]), LiveSettings())
    trips = str(layout["gallery"] / "trips")
    assert listing(picker, "gallery", trips).videos == []
    videos = asyncio.run(picker.list("gallery", trips, videos=True)).videos
    assert [(v.name, v.rel, v.size) for v in videos] == [("a.mp4", "gallery/trips/a.mp4", 1), ("B.MOV", "gallery/trips/B.MOV", 2)]
