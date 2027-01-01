from __future__ import annotations

import asyncio
import dataclasses

import pytest

from mediatools.application import (
    AuthenticationRequiredError,
    AuthService,
    AuthSetupCompleteError,
    InvalidCredentialsError,
    PermissionDeniedError,
    StoredSession,
    StoredUser,
    UserConflictError,
    UsernameTakenError,
)
from mediatools.application.auth import hash_session_token, role_allows
from mediatools.contracts import (
    BootstrapRequest,
    LoginRequest,
    Permission,
    UserCreateRequest,
    UserRole,
)


class MemoryAuthStore:
    def __init__(self) -> None:
        self.users: dict[str, StoredUser] = {}
        self.sessions: dict[str, StoredSession] = {}
        self.indexes_created = False

    async def create_indexes(self) -> None:
        self.indexes_created = True

    async def has_users(self) -> bool:
        return bool(self.users)

    async def insert_user(self, record: StoredUser) -> None:
        if any(
            user.username_key == record.username_key for user in self.users.values()
        ):
            raise UsernameTakenError(record.username)
        if record.initial_admin and self.users:
            raise UsernameTakenError(record.username)
        self.users[record.id] = record

    async def list_users(self) -> list[StoredUser]:
        return sorted(
            self.users.values(), key=lambda user: (user.username_key, user.id)
        )

    async def get_user(self, user_id: str) -> StoredUser | None:
        return self.users.get(user_id)

    async def find_user_by_username_key(
        self, username_key_value: str
    ) -> StoredUser | None:
        return next(
            (
                user
                for user in self.users.values()
                if user.username_key == username_key_value
            ),
            None,
        )

    async def set_user_disabled(
        self, user_id: str, disabled: bool
    ) -> StoredUser | None:
        if (user := self.users.get(user_id)) is None:
            return None
        changed = dataclasses.replace(user, disabled=disabled)
        self.users[user_id] = changed
        return changed

    async def insert_session(self, record: StoredSession) -> None:
        self.sessions[record.token_hash] = record

    async def find_session(self, token_hash: str) -> StoredSession | None:
        return self.sessions.get(token_hash)

    async def delete_session(self, token_hash: str) -> bool:
        return self.sessions.pop(token_hash, None) is not None

    async def delete_user_sessions(self, user_id: str) -> int:
        removed = [
            token_hash
            for token_hash, session in self.sessions.items()
            if session.user_id == user_id
        ]
        for token_hash in removed:
            del self.sessions[token_hash]
        return len(removed)


def service(
    store: MemoryAuthStore | None = None, *, enforce: bool = True
) -> AuthService:
    return AuthService(store=store, enforce=enforce, password_iterations=100_000)


def run(awaitable):
    return asyncio.run(awaitable)


def test_bootstrap_login_logout_and_session_digest() -> None:
    store = MemoryAuthStore()
    auth = service(store)

    admin = run(
        auth.bootstrap(BootstrapRequest(username=" Alice ", password="correct horse"))
    )
    login = run(auth.login(LoginRequest(username="ALICE", password="correct horse")))

    assert admin.role is UserRole.ADMIN
    assert admin.model_dump() == {
        "id": admin.id,
        "username": "Alice",
        "role": UserRole.ADMIN,
        "disabled": False,
        "created_at": admin.created_at,
    }
    stored_user = next(iter(store.users.values()))
    assert stored_user.password_hash != "correct horse"
    assert stored_user.password_salt != stored_user.password_hash
    assert stored_user.password_iterations == 100_000
    assert login.session_token not in store.sessions
    assert hash_session_token(login.session_token) in store.sessions
    assert run(auth.authenticate(login.session_token)).id == admin.id
    assert run(auth.logout(login.session_token)).revoked
    assert run(auth.authenticate(login.session_token)) is None


def test_bootstrap_and_username_are_unique_and_bad_credentials_are_generic() -> None:
    store = MemoryAuthStore()
    auth = service(store)
    run(auth.bootstrap(BootstrapRequest(username="Alice", password="password-one")))

    with pytest.raises(AuthSetupCompleteError):
        run(auth.bootstrap(BootstrapRequest(username="Bob", password="password-two")))
    with pytest.raises(InvalidCredentialsError):
        run(auth.login(LoginRequest(username="missing", password="password-one")))
    with pytest.raises(InvalidCredentialsError):
        run(auth.login(LoginRequest(username="alice", password="wrong-password")))
    with pytest.raises(UserConflictError):
        run(
            auth.create_user(
                UserCreateRequest(username="ALICE", password="password-three"),
                actor=run(
                    auth.login(LoginRequest(username="Alice", password="password-one"))
                ).user,
            )
        )


def test_user_management_permissions_and_disable_revoke_sessions() -> None:
    store = MemoryAuthStore()
    auth = service(store)
    admin = run(
        auth.bootstrap(BootstrapRequest(username="admin", password="admin-pass"))
    )
    viewer = run(
        auth.create_user(
            UserCreateRequest(
                username="viewer", password="viewer-pass", role=UserRole.VIEWER
            ),
            actor=admin,
        )
    )
    viewer_login = run(
        auth.login(LoginRequest(username="viewer", password="viewer-pass"))
    )

    assert [item.username for item in run(auth.list_users(admin)).users] == [
        "admin",
        "viewer",
    ]
    with pytest.raises(UserConflictError):
        run(auth.disable_user(admin.id, actor=admin))
    with pytest.raises(PermissionDeniedError):
        run(auth.list_users(viewer))
    with pytest.raises(AuthenticationRequiredError):
        run(auth.list_users())

    disabled = run(auth.set_user_disabled(viewer.id, actor=admin))
    assert disabled.disabled and not store.sessions
    assert run(auth.authenticate(viewer_login.session_token)) is None
    with pytest.raises(InvalidCredentialsError):
        run(auth.login(LoginRequest(username="viewer", password="viewer-pass")))


def test_roles_and_backward_compatible_unenforced_mode() -> None:
    assert role_allows(UserRole.VIEWER, Permission.VIEW)
    assert not role_allows(UserRole.VIEWER, Permission.ORGANIZE)
    assert role_allows(UserRole.ORGANIZER, Permission.ORGANIZE)
    assert not role_allows(UserRole.ORGANIZER, Permission.ADMINISTER)
    assert role_allows(UserRole.ADMIN, Permission.ADMINISTER)

    old_single_user = service(enforce=False)
    assert run(old_single_user.require_user(None)) is None
    old_single_user.check_permission(None, Permission.ADMINISTER)
    assert old_single_user.allows(None, Permission.ADMINISTER)
    assert not (run(old_single_user.status()).configured)
