from __future__ import annotations

from urllib.parse import quote

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from mediatools.contracts import Permission

from .routers.auth import SESSION_COOKIE

PUBLIC_PATHS = {
    "/login",
    "/api/auth/status",
    "/api/auth/bootstrap",
    "/api/auth/login",
}
ADMIN_PREFIXES = (
    "/admin",
    "/settings",
    "/layout",
    "/browse",
    "/upload",
    "/telemetry",
    "/jobs",
    "/api/settings",
    "/api/database",
    "/api/libraries",
    "/api/fs",
    "/api/uploads",
    "/api/health",
    "/api/gallery/issues",
    "/api/gallery/duplicates",
    "/api/gallery/history",
    "/api/auth/users",
)
VIEW_WRITE_PATHS = (
    "/api/telemetry/events",
    "/api/transcripts",
)
ADMIN_WRITE_EXACT_PREFIXES = (
    "/api/jobs/apply-layout",
    "/api/jobs/delete-item",
    "/api/jobs/move",
    "/api/jobs/move-item",
)


class AuthorizationMiddleware(BaseHTTPMiddleware):
    """Authenticate optional local sessions and enforce role permissions by request surface."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint,
    ) -> Response:
        auth = getattr(request.app.state, "auth", None)
        if auth is None or request.url.path.startswith("/static/"):
            return await call_next(request)

        principal = await auth.authenticate(request.cookies.get(SESSION_COOKIE))
        request.state.principal = principal
        if request.url.path in PUBLIC_PATHS:
            return await call_next(request)
        if not auth.enforcement_enabled:
            return await call_next(request)
        if principal is None:
            return _unauthenticated(request)

        permission = _required_permission(request)
        if not auth.allows(principal, permission):
            return JSONResponse(
                status_code=403,
                content={"detail": "This user does not have the required permission."},
            )
        return await call_next(request)


def _required_permission(request: Request) -> Permission:
    path = request.url.path
    if path.startswith(ADMIN_PREFIXES):
        return Permission.ADMINISTER
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return Permission.VIEW
    if path.startswith(VIEW_WRITE_PATHS) or (
        path.startswith("/api/media-metadata/") and path.endswith("/watch")
    ):
        return Permission.VIEW
    if path.startswith(ADMIN_WRITE_EXACT_PREFIXES):
        return Permission.ADMINISTER
    return Permission.ORGANIZE


def _unauthenticated(request: Request) -> Response:
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            status_code=401,
            content={"detail": "Authentication is required."},
        )
    next_path = request.url.path
    if request.url.query:
        next_path = f"{next_path}?{request.url.query}"
    return RedirectResponse(url=f"/login?next={quote(next_path)}", status_code=303)
