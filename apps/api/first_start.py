'''Startup work on the database.'''
from __future__ import annotations

from pymongo.asynchronous.database import AsyncDatabase

from mediatools.application.library_setup import prepare_libraries
from mediatools.index_db import LibraryCollection, LibraryRecord, SettingsCollection
from mediatools.jobs import MongoJobRepository


async def prepare_database(
    database: AsyncDatabase,
    settings: SettingsCollection,
    libraries: LibraryCollection,
    jobs: MongoJobRepository,
    job_scope: str,
) -> None:
    '''Create the site settings document and finish any database migration that is ready.'''
    await settings.create({})
    await prepare_library_database(database, libraries, jobs, job_scope)


async def prepare_library_database(
    database: AsyncDatabase,
    libraries: LibraryCollection,
    jobs: MongoJobRepository,
    job_scope: str,
) -> LibraryRecord | None:
    '''Migrate a legacy single-root database once its library has been added in Admin.'''
    library = await prepare_libraries(database, libraries)
    if library is not None:
        await jobs.change_scope(str(library.path), job_scope)
        await libraries.mark_migrated()
    return library
