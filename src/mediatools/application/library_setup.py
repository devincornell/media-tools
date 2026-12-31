from __future__ import annotations

import logging

from pymongo.asynchronous.database import AsyncDatabase

from ..index_db import (
    LibraryCollection,
    LibraryRecord,
    has_legacy_paths,
    migrate_to_libraries,
)

logger = logging.getLogger(__name__)


async def prepare_libraries(database: AsyncDatabase, store: LibraryCollection) -> LibraryRecord | None:
    '''Upgrade a single-root database once exactly one library identifies the old root.'''
    state = await store.state()
    if state.paths_migrated:
        return None
    if not await has_legacy_paths(database):
        await store.mark_migrated()
        return None

    libraries = await store.list_all()
    if len(libraries) != 1:
        logger.warning(
            "A legacy single-root database still needs path migration. Add the original media folder as its first "
            "library in Admin, then do not add another library before setup completes."
        )
        return None

    library = libraries[0]
    logger.info("Upgrading stored paths to library %r", library.name)
    await migrate_to_libraries(database, library.name, state.started_at)
    return library
