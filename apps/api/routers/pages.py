from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from ..dependencies import GalleryDep, RendererDep
from ..settings import TEMPLATES_DIR

router = APIRouter(tags=["pages"])


@router.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse(url="/page/")


@router.get("/page", include_in_schema=False)
async def page_redirect() -> RedirectResponse:
    return RedirectResponse(url="/page/")


@router.get("/page/{page_path:path}", response_class=HTMLResponse)
async def gallery_page(page_path: str, gallery: GalleryDep, renderer: RendererDep) -> str:
    return renderer.render_gallery(await gallery.directory_page(page_path))


@router.get("/reel", include_in_schema=False)
async def reel_redirect() -> RedirectResponse:
    return RedirectResponse(url="/page/?reels=1")


@router.get("/reel/{page_path:path}", response_class=HTMLResponse, response_model=None)
async def reels_page(page_path: str, gallery: GalleryDep, renderer: RendererDep, embed: str | None = None) -> str | RedirectResponse:
    if embed != "gallery":
        return RedirectResponse(url=f"/page/{quote(page_path, safe='/')}?reels=1")
    return renderer.render_reels(await gallery.directory_page(page_path))


@router.get("/browse", include_in_schema=False)
async def browse_page() -> FileResponse:
    return FileResponse(TEMPLATES_DIR / "browse.html", media_type="text/html")


@router.get("/telemetry", include_in_schema=False)
async def telemetry_page() -> FileResponse:
    return FileResponse(TEMPLATES_DIR / "telemetry.html", media_type="text/html")
