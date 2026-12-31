from __future__ import annotations

import asyncio
import datetime
import os
from collections.abc import Collection, Mapping
from pathlib import Path

import pytest
from pydantic import SecretStr

from apps.api.composition import refuse_root_user
from apps.api.settings import ServerConfig, Settings
from mediatools.application import InvalidSettingError, LiveSettings, SettingsService
from mediatools.application.database_view import MAX_ITEMS, MAX_TEXT, _plain
from mediatools.application.studio.ai import StudioAssistant
from mediatools.contracts import SettingsUpdate, SettingsView
from mediatools.index_db import SiteSettings


class FakeStore:
    def __init__(self, **values: object):
        self.values = values

    async def load(self) -> SiteSettings:
        return SiteSettings.model_validate(self.values)

    async def change(self, values: Mapping[str, object], reset: Collection[str] = ()) -> None:
        self.values = {k: v for k, v in {**self.values, **values}.items() if k not in reset}


def service(store: FakeStore, *allowed: Path, **live: object) -> SettingsService:
    settings = LiveSettings(store=store, **live)  # type: ignore[arg-type]
    return SettingsService(settings=settings, store=store, allowed_roots=allowed or (Path("/"),), run_worker=True)


def update(svc: SettingsService, **changes: object) -> SettingsView:
    return asyncio.run(svc.update(SettingsUpdate(**changes)))  # type: ignore[arg-type]


def test_update_changes_only_what_was_given_and_null_restores_the_default(tmp_path: Path):
    store = FakeStore(max_clip_duration=30.0, worker_concurrency=2)
    svc = service(store)
    view = update(svc, thumb_path=str(tmp_path / "thumbs"), worker_concurrency=None)
    assert (view.values.max_clip_duration, view.values.worker_concurrency) == (30.0, view.defaults.worker_concurrency)
    assert view.values.thumb_path == str(tmp_path / "thumbs") and (tmp_path / "thumbs").is_dir()  # created
    assert svc.settings.thumb_path == tmp_path / "thumbs" and "worker_concurrency" not in store.values


def test_invalid_changes_are_rejected_as_a_whole(tmp_path: Path):
    (tmp_path / "file").write_bytes(b"")
    for changes, message in [
        ({"thumb_path": str(tmp_path / "a" / "b")}, "Folder not found"),
        ({"thumb_path": str(tmp_path / "file")}, "Not a folder"),
        ({"thumb_path": "relative"}, "Enter an absolute path"),
        ({"thumb_path": str(tmp_path / "new"), "flow_cache_path": str(tmp_path / "a" / "b")}, "Folder not found"),
        ({"thumb_path": str(tmp_path / "new"), "copy_source_roots": [str(tmp_path / "nope")]}, "Folder not found"),
    ]:
        store = FakeStore()
        with pytest.raises(InvalidSettingError, match=message):
            update(service(store), **changes)
        assert store.values == {} and not (tmp_path / "new").exists(), changes


@pytest.mark.skipif(os.geteuid() == 0, reason="permission checks are meaningless as root")
def test_output_folders_must_be_writable(tmp_path: Path):
    tmp_path.chmod(0o555)
    try:
        for path, message in [(tmp_path, "can't write"), (tmp_path / "new", "can't create")]:
            with pytest.raises(InvalidSettingError, match=message):
                update(service(FakeStore()), thumb_path=str(path))
    finally:
        tmp_path.chmod(0o755)


def test_folders_are_limited_to_the_allowed_roots(tmp_path: Path):
    allowed, outside = tmp_path / "allowed", tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    svc = service(FakeStore(), allowed)
    for changes in ({"thumb_path": str(outside)}, {"copy_source_roots": [str(allowed), str(allowed / ".." / "outside")]}):
        with pytest.raises(InvalidSettingError, match="SITE_ALLOWED_ROOTS"):
            update(svc, **changes)
    assert update(svc, copy_source_roots=[str(allowed), f"{allowed}/"]).values.copy_source_roots == [str(allowed)]


def test_configured_folders_can_be_kept_while_missing(tmp_path: Path):
    gone, thumbs = tmp_path / "gone", tmp_path / "drive" / "thumbs"
    svc = service(FakeStore(copy_source_roots=[str(gone)], thumb_path=str(thumbs)))
    view = update(svc, copy_source_roots=[str(gone), str(tmp_path)], thumb_path=str(thumbs))
    assert view.values.copy_source_roots == [str(gone), str(tmp_path)]
    assert set(view.unavailable) == {str(gone), str(thumbs)} and svc.settings.missing_thumb_folder() == thumbs


def test_clear_flow_cache_removes_contents_but_keeps_folder(tmp_path: Path):
    cache = tmp_path / "cache"
    nested = cache / "video-settings"
    nested.mkdir(parents=True)
    (cache / "key.json").write_text("root")
    (nested / "0000000.npy").write_bytes(b"flow")
    (cache / "pointer").symlink_to(nested / "0000000.npy")
    svc = service(FakeStore(flow_cache_path=str(cache)))

    cleared = asyncio.run(svc.clear_flow_cache())

    assert cache.is_dir() and not list(cache.iterdir())
    assert (
        cleared.path,
        cleared.files,
        cleared.directories,
        cleared.bytes,
    ) == (str(cache), 3, 1, 4 + len("root"))


def test_clear_flow_cache_refuses_symlink_folder(tmp_path: Path):
    real, cache = tmp_path / "real", tmp_path / "cache"
    real.mkdir()
    cache.symlink_to(real, target_is_directory=True)
    svc = service(FakeStore(flow_cache_path=str(cache)))

    with pytest.raises(InvalidSettingError, match="symlink"):
        asyncio.run(svc.clear_flow_cache())


def test_gemini_key_is_never_shown_and_switches_the_assistant_at_once():
    store = FakeStore()
    svc = service(store)
    assistant = StudioAssistant(studio=None, settings=svc.settings)  # type: ignore[arg-type]
    assert not assistant.current().status().enabled

    view = update(svc, gemini_api_key="top-secret")
    assert view.gemini_api_key_source == "settings" and "top-secret" not in view.model_dump_json()
    enabled = assistant.current()
    assert enabled.status().enabled and assistant.current() is enabled  # rebuilt only when the key changes

    assert update(svc, gemini_api_key="  ").gemini_api_key_source is None
    assert not assistant.current().status().enabled
    fallback = service(store, environment_gemini_api_key=SecretStr("from-env"))
    assert asyncio.run(fallback.view()).gemini_api_key_source == "environment"


def test_only_the_database_has_to_be_configured_at_startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in ("site_allowed_roots", "site_library_roots", "gemini_api_key"):
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("SITE_MONGODB_URL", "mongodb://127.0.0.1")
    monkeypatch.setenv("SITE_DATABASE_NAME", "db")
    config = ServerConfig.from_settings(Settings(_env_file=None))  # type: ignore[call-arg]
    assert config.allowed_roots == (Path("/"),)

    # A limit set under the earlier name must not silently disappear.
    monkeypatch.setenv("SITE_LIBRARY_ROOTS", f'["{tmp_path}"]')
    assert ServerConfig.from_settings(Settings(_env_file=None)).allowed_roots == (tmp_path,)  # type: ignore[call-arg]


def test_removed_one_time_settings_are_ignored(monkeypatch: pytest.MonkeyPatch):
    removed = (
        "SITE_ROOT_PATH", "SITE_THUMB_PATH", "SITE_MAX_CLIP_DURATION", "SITE_COPY_SOURCE_ROOTS",
        "SITE_WORKER_CONCURRENCY", "SITE_JOB_LEASE_SECONDS", "SITE_FLOW_CACHE_PATH",
    )
    for name in removed:
        monkeypatch.setenv(name, '["/does/not/exist"]')
    settings = Settings(site_mongodb_url="mongodb://127.0.0.1", site_database_name="db", _env_file=None)  # type: ignore[call-arg]
    assert not any(name.lower() in settings.model_fields_set for name in removed)


def test_server_refuses_to_run_as_root(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("apps.api.composition.os.geteuid", lambda: 0)
    with pytest.raises(RuntimeError, match="refuses to run as root"):
        refuse_root_user()


def test_documents_are_shortened_and_converted_to_json():
    when = datetime.datetime(2024, 1, 2)
    shown = _plain({"when": when, "text": "x" * (MAX_TEXT + 5), "items": list(range(MAX_ITEMS + 3)), "nan": float("nan"), "b": b"123"})
    assert isinstance(shown, dict)
    assert shown["when"] == "2024-01-02T00:00:00+00:00" and shown["nan"] == "nan" and shown["b"] == "(3 bytes)"
    assert str(shown["text"]).endswith("(5 more characters)")
    assert isinstance(shown["items"], list) and shown["items"][-1] == "\u2026 3 more" and len(shown["items"]) == MAX_ITEMS + 1
