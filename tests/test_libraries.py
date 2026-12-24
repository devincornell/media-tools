from __future__ import annotations

from pathlib import Path

import pytest

from mediatools.application import (
    InvalidLibraryError,
    Libraries,
    PathOutsideRootError,
)
from mediatools.application.libraries import check_name, overlap_problem, suggest_name


@pytest.fixture
def libraries(tmp_path: Path) -> Libraries:
    # `film` is a string prefix of `films`, but they are unrelated folders.
    for name in ("film", "films"):
        (tmp_path / name).mkdir()
    return Libraries.of(film=tmp_path / "film", shows=tmp_path / "films")


@pytest.mark.parametrize(("rel", "expected"), [
    ("film", "film"), ("film/", "film"), ("shows/a/b.mp4", "films/a/b.mp4"), ("./shows/x/../b.mp4", "films/b.mp4"),
])
def test_gallery_paths_round_trip(libraries: Libraries, tmp_path: Path, rel: str, expected: str):
    path = libraries.resolve(rel)
    assert path == tmp_path / expected
    assert libraries.resolve(libraries.rel(path)) == path


@pytest.mark.parametrize("rel", ["", ".", "film/..", "..", "film/../../films", "films", "nope/a", "/etc/passwd"])
def test_paths_outside_libraries_are_rejected(libraries: Libraries, rel: str):
    with pytest.raises(PathOutsideRootError):
        libraries.resolve(rel)


def test_held_by_sees_through_linked_parents_but_not_the_item_itself(libraries: Libraries, tmp_path: Path):
    alias, link = tmp_path / "alias", tmp_path / "film" / "link"
    alias.symlink_to(tmp_path)
    link.symlink_to(tmp_path / "films")
    for source in (tmp_path, tmp_path / "films", alias / "films"):
        assert libraries.held_by(source) is not None
    assert libraries.held_by(link) is None  # removing a link leaves the library's folder in place
    assert libraries.held_by(tmp_path / "film" / "sub") is None


def test_overlapping_folders_are_refused(libraries: Libraries, tmp_path: Path):
    for path in (tmp_path, tmp_path / "film", tmp_path / "film" / "sub"):
        assert overlap_problem(path, libraries.items) is not None
    assert overlap_problem(tmp_path / "filmstrips", libraries.items) is None


@pytest.mark.parametrize("name", ["", "  ", ".", "..", ".hidden", "a/b", "a?b", "50%", "a\nb", "x" * 65])
def test_invalid_names_are_rejected(name: str):
    with pytest.raises(InvalidLibraryError):
        check_name(name)


@pytest.mark.parametrize(("folder", "taken", "expected"), [
    ("/m/Movies", [], "Movies"), ("/m/Movies", ["movies", "Movies-2"], "Movies-3"), ("/m/.sys", [], "sys"),
    ("/m/50% & more?", [], "50- - more-"), ("/", [], "Library"), ("/m/Été", [], "Été"), ("/m/" + "x" * 200, [], "x" * 59),
])
def test_suggested_names_are_valid_and_unique(folder: str, taken: list[str], expected: str):
    name = suggest_name(Path(folder), taken)
    assert name == expected and check_name(name) == name
