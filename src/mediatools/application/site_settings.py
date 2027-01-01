from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import shutil
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Literal, Protocol

import pydantic

from ..contracts.settings import (
    FlowCacheClearView,
    ServerInfo,
    SettingsUpdate,
    SettingsValues,
    SettingsView,
)
from ..index_db import SiteSettings
from .errors import InvalidSettingError, PathOutsideRootError
from .paths import is_unrestricted, resolve_allowed_source

logger = logging.getLogger(__name__)


class SettingsStore(Protocol):
    async def load(self) -> SiteSettings | None: ...
    async def change(self, values: Mapping[str, object], reset: Collection[str] = ()) -> None: ...


class LiveSettings:
    '''The site settings in effect. They change while the application runs, so read them when they are needed instead
    of keeping copies; a job that needs one value throughout should read it once.'''

    def __init__(
        self,
        values: SiteSettings | None = None,
        store: SettingsStore | None = None,
        environment_gemini_api_key: pydantic.SecretStr | None = None,
    ):
        self.values = values or SiteSettings()
        self._store = store
        self._environment_gemini_api_key = environment_gemini_api_key

    async def refresh(self) -> None:
        '''Reload from the store, since another process may have changed a setting.'''
        if self._store is not None:
            self.values = await self._store.load() or SiteSettings()

    @property
    def thumb_path(self) -> Path:
        return self.values.thumb_path

    @property
    def max_clip_duration(self) -> float:
        return self.values.max_clip_duration

    @property
    def copy_source_roots(self) -> tuple[Path, ...]:
        return self.values.copy_source_roots

    @property
    def flow_cache_path(self) -> Path:
        return self.values.flow_cache_path

    @property
    def gemini_api_key(self) -> pydantic.SecretStr | None:
        return self.values.gemini_api_key or self._environment_gemini_api_key

    @property
    def gemini_api_key_source(self) -> Literal["settings", "environment"] | None:
        if self.values.gemini_api_key:
            return "settings"
        return "environment" if self._environment_gemini_api_key else None

    @property
    def auth_required(self) -> bool:
        return self.values.auth_required

    async def worker_limits(self) -> tuple[int, float]:
        '''Current job concurrency and lease seconds.'''
        await self.refresh()
        return self.values.worker_concurrency, self.values.job_lease_seconds

    def missing_thumb_folder(self) -> Path | None:
        '''The thumbnail folder if it was chosen by the user but doesn't exist, as on an unplugged drive.

        It must not be created then, because that would put the thumbnails on another disk.
        '''
        chosen = self.thumb_path != SiteSettings().thumb_path
        return self.thumb_path if chosen and not self.thumb_path.is_dir() else None


@dataclasses.dataclass(frozen=True)
class SettingsService:
    '''Shows and changes the site settings.'''

    settings: LiveSettings
    store: SettingsStore
    allowed_roots: tuple[Path, ...]
    run_worker: bool

    async def view(self) -> SettingsView:
        await self.settings.refresh()
        return SettingsView(
            values=_values(self.settings.values),
            defaults=_values(SiteSettings()),
            unavailable=await asyncio.to_thread(self._unavailable),
            gemini_api_key_source=self.settings.gemini_api_key_source,
            server=ServerInfo(run_worker=self.run_worker, allowed_roots=[str(p) for p in self.allowed_roots]),
        )

    async def update(self, change: SettingsUpdate) -> SettingsView:
        '''Apply all of `change`, or nothing if any part of it is invalid.'''
        await self.settings.refresh()
        given = {name: getattr(change, name) for name in change.model_fields_set}
        key = given.get("gemini_api_key")
        if key is not None and not key.get_secret_value().strip():
            given["gemini_api_key"] = None
        reset = {name for name, value in given.items() if value is None}
        values = await asyncio.to_thread(self._check, {k: v for k, v in given.items() if k not in reset})
        await self.store.change(values, reset)
        if given:
            logger.info("Changed settings: %s", ", ".join(sorted(given)))
        return await self.view()

    async def clear_flow_cache(self) -> FlowCacheClearView:
        '''Delete the configured particle-simulation cache without removing the cache folder itself.'''
        await self.settings.refresh()
        return await asyncio.to_thread(self._clear_flow_cache, self.settings.flow_cache_path)

    @staticmethod
    def _clear_flow_cache(path: Path) -> FlowCacheClearView:
        if path.is_symlink():
            raise InvalidSettingError(f"The cache folder is a symlink; refusing to clear {path}.")
        if not path.exists():
            return FlowCacheClearView(path=str(path), files=0, directories=0, bytes=0)
        if not path.is_dir():
            raise InvalidSettingError(f"Not a folder: {path}")

        files = directories = byte_count = 0
        for entry in list(path.iterdir()):
            if entry.is_symlink() or not entry.is_dir():
                if not entry.is_symlink():
                    try:
                        byte_count += entry.stat().st_size
                    except OSError:
                        pass
                entry.unlink()
                files += 1
                continue
            for root, dir_names, file_names in os.walk(entry):
                directories += len(dir_names)
                for name in file_names:
                    try:
                        byte_count += (Path(root) / name).stat().st_size
                    except OSError:
                        pass
                files += len(file_names)
            shutil.rmtree(entry)
            directories += 1
        logger.info("Cleared particle-simulation cache at %s", path)
        return FlowCacheClearView(
            path=str(path),
            files=files,
            directories=directories,
            bytes=byte_count,
        )

    def _check(self, given: dict[str, object]) -> dict[str, object]:
        current = self.settings.values
        checked = dict(given)
        # Creating a folder comes last, so that a rejected change leaves nothing behind.
        if (roots := given.get("copy_source_roots")) is not None:
            assert isinstance(roots, list)
            checked["copy_source_roots"] = self._source_folders(roots, current.copy_source_roots)
        folders = {
            name: self._resolve(str(given[name])) for name in ("thumb_path", "flow_cache_path")
            if name in given and given[name] != str(getattr(current, name))
        }
        for path in folders.values():
            if path.exists() and not path.is_dir():
                raise InvalidSettingError(f"Not a folder: {path}")
            if not path.exists() and not path.parent.is_dir():
                raise InvalidSettingError(f"Folder not found: {path.parent}")
        for name, path in folders.items():
            try:
                path.mkdir(exist_ok=True)
            except OSError as e:
                raise InvalidSettingError(f"The server can't create {path}: {e.strerror}") from e
            if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
                raise InvalidSettingError(f"The server can't write to {path}.")
            checked[name] = path.resolve()
        return checked

    def _source_folders(self, raws: list[str], current: tuple[Path, ...]) -> list[Path]:
        '''The folders without repeats. Ones that are already configured are kept even if they are missing right now.'''
        folders: dict[Path, None] = {}
        for raw in raws:
            path = Path(os.path.normpath(raw))
            if path not in current:
                path = self._resolve(raw)
                if not path.is_dir():
                    raise InvalidSettingError(f"Folder not found: {raw}")
                if not os.access(path, os.R_OK | os.X_OK):
                    raise InvalidSettingError(f"The server can't read {raw}.")
                path = path.resolve()
            folders[path] = None
        return list(folders)

    def _resolve(self, raw: str) -> Path:
        try:
            return resolve_allowed_source(raw, self.allowed_roots)
        except PathOutsideRootError as e:
            if is_unrestricted(self.allowed_roots):
                raise InvalidSettingError(f"Enter an absolute path: {raw}") from e
            allowed = ", ".join(str(p) for p in self.allowed_roots)
            raise InvalidSettingError(
                f"{raw} is not an absolute path inside a folder this server may use ({allowed}). "
                "The limit is set with SITE_ALLOWED_ROOTS when the server starts."
            ) from e

    def _unavailable(self) -> list[str]:
        values, defaults = self.settings.values, SiteSettings()
        needed = {p: p for p in values.copy_source_roots}
        if values.thumb_path != defaults.thumb_path:
            needed[values.thumb_path] = values.thumb_path
        if values.flow_cache_path != defaults.flow_cache_path and not values.flow_cache_path.exists():
            needed[values.flow_cache_path] = values.flow_cache_path.parent  # created when it is first used
        return [str(p) for p, folder in needed.items() if not (folder.is_dir() and os.access(folder, os.R_OK | os.X_OK))]


def _values(settings: SiteSettings) -> SettingsValues:
    return SettingsValues(
        thumb_path=str(settings.thumb_path),
        thumb_width=settings.thumb_width,
        thumb_duration=settings.thumb_duration,
        thumb_fps=settings.thumb_fps,
        thumb_workers=settings.thumb_workers,
        max_clip_duration=settings.max_clip_duration,
        copy_source_roots=[str(p) for p in settings.copy_source_roots],
        flow_cache_path=str(settings.flow_cache_path),
        worker_concurrency=settings.worker_concurrency,
        job_lease_seconds=settings.job_lease_seconds,
        auth_required=settings.auth_required,
    )
