from __future__ import annotations

import datetime

from fastapi import APIRouter, Request, Response

from mediatools.application import AuthenticationRequiredError
from mediatools.contracts import (
    AuthStatus,
    BootstrapRequest,
    LoginRequest,
    LogoutView,
    Permission,
    UserCreateRequest,
    UserList,
    UserView,
)

from ..dependencies import AuthDep

router = APIRouter(prefix="/api/auth", tags=["authentication"])
SESSION_COOKIE = "mediatools_session"


@router.get("/status")
async def auth_status(auth: AuthDep) -> AuthStatus:
    return await auth.status()


@router.post("/bootstrap")
async def bootstrap(
    body: BootstrapRequest, request: Request, response: Response, auth: AuthDep,
) -> UserView:
    user = await auth.bootstrap(body)
    login = await auth.login(LoginRequest(username=body.username, password=body.password))
    _set_cookie(request, response, login.session_token, login.expires_at)
    return user


@router.post("/login")
async def login(
    body: LoginRequest, request: Request, response: Response, auth: AuthDep,
) -> UserView:
    result = await auth.login(body)
    _set_cookie(request, response, result.session_token, result.expires_at)
    return result.user


@router.post("/logout")
async def logout(request: Request, response: Response, auth: AuthDep) -> LogoutView:
    token = request.cookies.get(SESSION_COOKIE)
    result = await auth.logout(token) if token else LogoutView(revoked=False)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return result


@router.get("/me")
async def current_user(request: Request, auth: AuthDep) -> UserView | None:
    principal = getattr(request.state, "principal", None)
    if principal is None and auth.enforcement_enabled:
        raise AuthenticationRequiredError("Authentication is required.")
    return principal


@router.get("/users")
async def list_users(request: Request, auth: AuthDep) -> UserList:
    principal = getattr(request.state, "principal", None)
    auth.check_permission(principal, Permission.ADMINISTER)
    return await auth.list_users(principal)


@router.post("/users", status_code=201)
async def create_user(
    body: UserCreateRequest, request: Request, auth: AuthDep,
) -> UserView:
    principal = getattr(request.state, "principal", None)
    return await auth.create_user(body, principal)


@router.post("/users/{user_id}/disable")
async def disable_user(user_id: str, request: Request, auth: AuthDep) -> UserView:
    principal = getattr(request.state, "principal", None)
    return await auth.disable_user(user_id, principal)


@router.post("/users/{user_id}/enable")
async def enable_user(user_id: str, request: Request, auth: AuthDep) -> UserView:
    principal = getattr(request.state, "principal", None)
    return await auth.set_user_disabled(user_id, False, principal)


def _set_cookie(
    request: Request, response: Response, token: str, expires_at: str,
) -> None:
    expires = datetime.datetime.fromisoformat(expires_at)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max(1, int((expires - datetime.datetime.now(datetime.UTC)).total_seconds())),
        expires=expires,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        path="/",
    )
