'''Startup work on the database, including the one-time import of settings that used to be environment variables.'''
from __future__ import annotations

import logging
from pathlib import Path

from pymongo.asynchronous.database import AsyncDatabase

from mediatools.application.library_setup import prepare_libraries
from mediatools.index_db import LibraryCollection, SettingsCollection, SiteSettings
from mediatools.jobs import MongoJobRepository

from .settings import OldSettings, ServerConfig

logger = logging.getLogger(__name__)


async def prepare_database(
    database: AsyncDatabase,
    config: ServerConfig,
    settings: SettingsCollection,
    libraries: LibraryCollection,
    jobs: MongoJobRepository,
    job_scope: str,
) -> None:
    '''Get a new or older database ready.

    The settings document is created last and marks the import as done, so a start that fails can be repeated.
    '''
    old = config.old_settings
    if await settings.load() is not None:
        if names := old.names():
            logger.warning(
                "Ignoring %s: these settings are now stored in database %r and changed in Admin. "
                "You can delete them from the environment, .env and start scripts.", ", ".join(names), config.database_name,
            )
        await prepare_libraries(database, libraries, None)
        return

    values = _checked(old)
    root = _folder("SITE_ROOT_PATH", old.site_root_path) if old.site_root_path is not None else None
    await prepare_libraries(database, libraries, root)
    if root is not None:
        await jobs.change_scope(str(root), job_scope)  # jobs from before libraries existed
    await settings.create(values)
    if names := old.names():
        logger.warning(
            "Imported %s into database %r. From now on they are changed in Admin and ignored here.",
            ", ".join(names), config.database_name,
        )


def _checked(old: OldSettings) -> dict[str, object]:
    '''The site settings among `old`, validated.'''
    values: dict[str, object] = {}
    if old.site_thumb_path is not None:
        values["thumb_path"] = _folder("SITE_THUMB_PATH", old.site_thumb_path)
    if old.site_copy_source_roots is not None:
        values["copy_source_roots"] = [_folder("SITE_COPY_SOURCE_ROOTS", p) for p in old.site_copy_source_roots]
    if old.site_flow_cache_path is not None:
        values["flow_cache_path"] = old.site_flow_cache_path.expanduser().resolve()  # created when it is first used
    if old.site_max_clip_duration is not None:
        values["max_clip_duration"] = old.site_max_clip_duration
    if old.site_worker_concurrency is not None:
        values["worker_concurrency"] = max(1, old.site_worker_concurrency)
    if old.site_job_lease_seconds is not None:
        values["job_lease_seconds"] = old.site_job_lease_seconds
    SiteSettings.model_validate(values)
    return values


def _folder(name: str, path: Path) -> Path:
    path = path.expanduser().resolve()
    if not path.is_dir():
        raise FileNotFoundError(f"{name}: folder not found: {path}")
    return path
