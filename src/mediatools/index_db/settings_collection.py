from __future__ import annotations

import dataclasses
import typing
from collections.abc import Collection, Mapping
from pathlib import Path

import pydantic
import pymongo.errors
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from ..contracts.settings import (
    JobLeaseSeconds,
    MaxClipDuration,
    ThumbDuration,
    ThumbFps,
    ThumbWidth,
    ThumbWorkers,
    WorkerConcurrency,
)
from ..user_cache import user_cache_dir

SETTINGS_COLLECTION = "site_settings"
SECRET_SETTINGS = frozenset({"gemini_api_key"})
_ID = "site"


class SiteSettings(pydantic.BaseModel):
    '''Settings of the whole site. Only the ones that were set are stored; the rest have these defaults.'''

    model_config = pydantic.ConfigDict(extra="ignore", frozen=True)

    thumb_path: Path = pydantic.Field(default_factory=lambda: user_cache_dir() / "thumbnails")
    thumb_width: ThumbWidth = 400
    thumb_duration: ThumbDuration = 10.0
    thumb_fps: ThumbFps = 3
    thumb_workers: ThumbWorkers = 2
    max_clip_duration: MaxClipDuration = 0.0
    copy_source_roots: tuple[Path, ...] = ()
    # Same default as the optical flow script, so cached flow is shared between the app and the command line.
    flow_cache_path: Path = pydantic.Field(default_factory=lambda: user_cache_dir() / "optical_flow")
    worker_concurrency: WorkerConcurrency = 4
    job_lease_seconds: JobLeaseSeconds = 60.0
    gemini_api_key: pydantic.SecretStr | None = None
    auth_required: bool = False


def _encode(value: object) -> object:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, pydantic.SecretStr):
        return value.get_secret_value()
    if isinstance(value, tuple | list):
        return [_encode(v) for v in value]
    return value


@dataclasses.dataclass(frozen=True)
class SettingsCollection:
    '''The one document holding the site settings.'''

    _collection: AsyncCollection

    @classmethod
    def from_database(cls, database: AsyncDatabase) -> typing.Self:
        return cls(database[SETTINGS_COLLECTION])

    async def load(self) -> SiteSettings | None:
        '''The stored settings, or None if this database has never been started with them.'''
        doc = await self._collection.find_one({"_id": _ID})
        return None if doc is None else SiteSettings.model_validate(doc)

    async def create(self, values: Mapping[str, object]) -> None:
        '''Store the first settings, unless another process has done so meanwhile.'''
        try:
            await self._collection.insert_one({"_id": _ID, **{k: _encode(v) for k, v in values.items()}})
        except pymongo.errors.DuplicateKeyError:
            pass

    async def change(self, values: Mapping[str, object], reset: Collection[str] = ()) -> None:
        '''Set only `values` and unset `reset`, so simultaneous changes to other settings are kept.'''
        update: dict[str, dict[str, object]] = {}
        if values:
            update["$set"] = {k: _encode(v) for k, v in values.items()}
        if reset:
            update["$unset"] = dict.fromkeys(reset, "")
        if update:
            await self._collection.update_one({"_id": _ID}, update, upsert=True)
