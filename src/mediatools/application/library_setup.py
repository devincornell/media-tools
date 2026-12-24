from __future__ import annotations

import logging
from pathlib import Path

from pymongo.asynchronous.database import AsyncDatabase

from ..index_db import (
    LibraryCollection,
    LibraryExistsError,
    LibraryRecord,
    has_legacy_paths,
    migrate_to_libraries,
)
from .libraries import overlap_problem, suggest_name

logger = logging.getLogger(__name__)


class LibrarySetupError(RuntimeError):
    '''The database can't be used with the current settings.'''


async def prepare_libraries(database: AsyncDatabase, store: LibraryCollection, initial_root: Path | None) -> None:
    '''Startup work: make `initial_root` a library the first time it is seen, and upgrade single-root databases.

    Each root is only ever added once, so a library removed by the user stays removed after a restart.
    '''
    state = await store.state()
    if initial_root is not None and str(initial_root) not in state.seeded_roots:
        existing = await store.list_all()
        if all(r.path != initial_root for r in existing):
            if problem := overlap_problem(initial_root, existing):
                logger.warning("SITE_ROOT_PATH was not added as a library: %s", problem)
            else:
                name = suggest_name(initial_root, [r.name for r in existing])
                try:
                    await store.insert(LibraryRecord(name=name, path_str=str(initial_root)))
                    logger.info("Added library %r at %s", name, initial_root)
                except LibraryExistsError:
                    pass  # another process starting at the same time added it

    if not state.paths_migrated:
        if await has_legacy_paths(database):
            library = next((r for r in await store.list_all() if r.path == initial_root), None)
            if library is None:
                raise LibrarySetupError(
                    "This database was created before libraries existed. Start once with SITE_ROOT_PATH set to its media "
                    "root, so that favorites, telemetry and jobs can be assigned to that library."
                )
            logger.info("Upgrading stored paths to library %r", library.name)
            await migrate_to_libraries(database, library.name, state.started_at)
        await store.mark_migrated()
    if initial_root is not None:
        await store.mark_seeded(initial_root)
