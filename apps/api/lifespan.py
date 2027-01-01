from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pymongo
from fastapi import FastAPI

from .composition import build_services
from .rendering import PageRenderer
from .settings import ServerConfig, Settings

logger = logging.getLogger(__name__)

WORKER_SHUTDOWN_TIMEOUT = 15.0


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.startup_settings or Settings()  # type: ignore[call-arg]
    config = ServerConfig.from_settings(settings)

    mongo_client: pymongo.AsyncMongoClient = pymongo.AsyncMongoClient(config.mongodb_url)
    stop = asyncio.Event()
    worker_task: asyncio.Task[None] | None = None
    try:
        services = await build_services(config, mongo_client[config.database_name])
        app.state.libraries = services.libraries
        app.state.settings = services.settings
        app.state.settings_admin = services.settings_admin
        app.state.database = services.database
        app.state.library_admin = services.library_admin
        app.state.gallery = services.gallery
        app.state.gallery_tree = services.gallery_tree
        app.state.disk_layout = services.disk_layout
        app.state.favorites = services.favorites
        app.state.folder_favorites = services.folder_favorites
        app.state.playlists = services.playlists
        app.state.browser = services.browser
        app.state.picker = services.picker
        app.state.uploads = services.uploads
        app.state.job_manager = services.job_manager
        app.state.media_jobs = services.media_jobs
        app.state.studio = services.studio
        app.state.studio_assistant = services.studio_assistant
        app.state.editor = services.editor
        app.state.telemetry = services.telemetry
        app.state.gallery_history = services.gallery_history
        app.state.gallery_issues = services.gallery_issues
        app.state.library_health = services.library_health
        app.state.content_metadata = services.content_metadata
        app.state.auth = services.auth
        app.state.renderer = PageRenderer()
        if config.run_worker:
            worker_task = asyncio.create_task(services.worker.run(stop))
        logger.info("Serving %d libraries (database %r, job worker %s)", len(services.libraries.items), config.database_name,
                    "on" if config.run_worker else "off")
        yield
    finally:
        stop.set()
        if worker_task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(worker_task), WORKER_SHUTDOWN_TIMEOUT)
            except TimeoutError:
                logger.warning("Job worker did not stop in time; its jobs will be recovered when their leases expire")
                worker_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await worker_task
        await mongo_client.aclose()
