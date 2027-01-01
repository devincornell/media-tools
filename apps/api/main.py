from __future__ import annotations

from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles

from .dependencies import refresh_shared_state
from .errors import register_exception_handlers
from .lifespan import lifespan
from .routers import (
    auth,
    editor,
    favorites,
    fs,
    gallery_features,
    jobs,
    libraries,
    listings,
    media,
    media_jobs,
    organize,
    pages,
    playlists,
    settings,
    studio,
    telemetry,
    uploads,
)
from .security import AuthorizationMiddleware
from .settings import STATIC_DIR, Settings


def create_app(config: Settings | None = None) -> FastAPI:
    '''Build the app. How to start is read from the environment at startup when `config` is not given.'''
    app = FastAPI(title="mediatools gallery", lifespan=lifespan, dependencies=[Depends(refresh_shared_state)])
    app.add_middleware(AuthorizationMiddleware)
    app.state.startup_settings = config
    register_exception_handlers(app)
    app.include_router(pages.router)
    app.include_router(media.router)
    app.include_router(listings.router)
    app.include_router(listings.api_router)
    app.include_router(organize.router)
    app.include_router(favorites.router)
    app.include_router(playlists.router)
    app.include_router(jobs.router)
    app.include_router(media_jobs.router)
    app.include_router(fs.router)
    app.include_router(libraries.router)
    app.include_router(settings.router)
    app.include_router(uploads.router)
    app.include_router(studio.router)
    app.include_router(editor.router)
    app.include_router(telemetry.router)
    app.include_router(gallery_features.router)
    app.include_router(auth.router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()
