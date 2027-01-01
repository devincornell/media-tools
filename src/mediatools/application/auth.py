from __future__ import annotations

import dataclasses
import datetime
import hashlib
import hmac
import secrets
import uuid
from collections.abc import Callable, Mapping
from typing import Final, Protocol

from pydantic import SecretStr

from ..contracts.auth import (
    AuthStatus,
    BootstrapRequest,
    LoginRequest,
    LoginView,
    LogoutView,
    Permission,
    UserCreateRequest,
    UserList,
    UserRole,
    UserView,
)
from .errors import (
    AuthenticationRequiredError,
    AuthNotConfiguredError,
    AuthSetupCompleteError,
    InvalidCredentialsError,
    PermissionDeniedError,
    UserConflictError,
    UserNotFoundError,
)

DEFAULT_PASSWORD_ITERATIONS: Final = 600_000
DEFAULT_SESSION_TTL_SECONDS: Final = 60 * 60 * 24 * 30
PASSWORD_HASH_ALGORITHM: Final = "pbkdf2_sha256"

_ROLE_LEVEL: Final[Mapping[UserRole, int]] = {
    UserRole.VIEWER: 1,
    UserRole.ORGANIZER: 2,
    UserRole.ADMIN: 3,
}
_PERMISSION_LEVEL: Final[Mapping[Permission, int]] = {
    Permission.VIEW: 1,
    Permission.ORGANIZE: 2,
    Permission.ADMINISTER: 3,
}
_DUMMY_SALT: Final = hashlib.sha256(b"mediatools-local-auth-timing-salt").digest()
_DUMMY_PASSWORD: Final = b"mediatools-local-auth-timing-password"


def _now() -> datetime.datetime:
    now = datetime.datetime.now(datetime.UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _as_utc(value: datetime.datetime) -> datetime.datetime:
    return (
        value.replace(tzinfo=datetime.UTC)
        if value.tzinfo is None
        else value.astimezone(datetime.UTC)
    )


def _iso(value: datetime.datetime) -> str:
    return _as_utc(value).isoformat().replace("+00:00", "Z")


def username_key(username: str) -> str:
    return username.strip().casefold()


def hash_password(
    password: str | SecretStr,
    *,
    salt: bytes | None = None,
    iterations: int = DEFAULT_PASSWORD_ITERATIONS,
) -> tuple[str, str]:
    """Return `(salt_hex, digest_hex)` for PBKDF2-HMAC-SHA256."""
    if iterations < 100_000:
        raise ValueError("PBKDF2 iterations must be at least 100000")
    raw = password.get_secret_value() if isinstance(password, SecretStr) else password
    salt_bytes = secrets.token_bytes(32) if salt is None else salt
    digest = hashlib.pbkdf2_hmac("sha256", raw.encode("utf-8"), salt_bytes, iterations)
    return salt_bytes.hex(), digest.hex()


def verify_password(
    password: str | SecretStr,
    *,
    salt_hex: str,
    digest_hex: str,
    iterations: int,
) -> bool:
    """Verify a PBKDF2-HMAC-SHA256 password with a constant-time comparison."""
    raw = password.get_secret_value() if isinstance(password, SecretStr) else password
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except ValueError:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", raw.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def hash_session_token(session_token: str) -> str:
    return hashlib.sha256(session_token.encode("utf-8")).hexdigest()


def role_allows(role: UserRole | str, permission: Permission | str) -> bool:
    """Whether a role grants a permission. Roles inherit all lower-level permissions."""
    try:
        parsed_role = UserRole(role)
        parsed_permission = Permission(permission)
    except ValueError:
        return False
    return _ROLE_LEVEL[parsed_role] >= _PERMISSION_LEVEL[parsed_permission]


def has_permission(
    principal: UserView | None,
    permission: Permission | str,
    *,
    enforcement_enabled: bool = True,
) -> bool:
    """Permission check with an explicit backward-compatible unauthenticated mode."""
    if not enforcement_enabled:
        return True
    return (
        principal is not None
        and not principal.disabled
        and role_allows(principal.role, permission)
    )


def require_permission(
    principal: UserView | None,
    permission: Permission | str,
    *,
    enforcement_enabled: bool = True,
) -> None:
    """Raise the applicable authentication or authorization error."""
    if not enforcement_enabled:
        return
    if principal is None:
        raise AuthenticationRequiredError("Authentication is required.")
    if not has_permission(principal, permission):
        raise PermissionDeniedError("This user does not have the required permission.")


@dataclasses.dataclass(frozen=True)
class StoredUser:
    """Persistence record. Never use this type as an API response."""

    id: str
    username: str
    username_key: str
    role: UserRole
    password_algorithm: str
    password_iterations: int
    password_salt: str
    password_hash: str
    disabled: bool
    created_at: datetime.datetime
    initial_admin: bool = False


@dataclasses.dataclass(frozen=True)
class StoredSession:
    """Persistence record containing only the one-way digest of a session token."""

    token_hash: str
    user_id: str
    created_at: datetime.datetime
    expires_at: datetime.datetime


class UsernameTakenError(Exception):
    """Persistence-level duplicate username."""


class AuthStore(Protocol):
    async def create_indexes(self) -> None: ...
    async def has_users(self) -> bool: ...
    async def insert_user(self, record: StoredUser) -> None: ...
    async def list_users(self) -> list[StoredUser]: ...
    async def get_user(self, user_id: str) -> StoredUser | None: ...
    async def find_user_by_username_key(
        self, username_key_value: str
    ) -> StoredUser | None: ...
    async def set_user_disabled(
        self, user_id: str, disabled: bool
    ) -> StoredUser | None: ...
    async def insert_session(self, record: StoredSession) -> None: ...
    async def find_session(self, token_hash: str) -> StoredSession | None: ...
    async def delete_session(self, token_hash: str) -> bool: ...
    async def delete_user_sessions(self, user_id: str) -> int: ...


@dataclasses.dataclass(frozen=True)
class AuthService:
    """Local authentication use cases, independent of HTTP and MongoDB composition.

    With no store or with `enforce=False`, permission helpers preserve the existing
    unauthenticated single-user behavior.
    """

    store: AuthStore | None = None
    enforce: bool | Callable[[], bool] = False
    session_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS
    password_iterations: int = DEFAULT_PASSWORD_ITERATIONS
    _dummy_digest_hex: str = dataclasses.field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.session_ttl_seconds < 1:
            raise ValueError("session_ttl_seconds must be positive")
        if self.password_iterations < 100_000:
            raise ValueError("password_iterations must be at least 100000")
        object.__setattr__(
            self,
            "_dummy_digest_hex",
            hashlib.pbkdf2_hmac(
                "sha256",
                _DUMMY_PASSWORD,
                _DUMMY_SALT,
                self.password_iterations,
            ).hex(),
        )

    @property
    def enforcement_enabled(self) -> bool:
        return self.enforce() if callable(self.enforce) else self.enforce

    async def status(self) -> AuthStatus:
        configured = self.store is not None
        setup_required = False
        if self.store is not None:
            setup_required = not await self.store.has_users()
        return AuthStatus(
            configured=configured,
            enforcement_enabled=self.enforcement_enabled,
            setup_required=setup_required,
        )

    async def bootstrap(self, request: BootstrapRequest) -> UserView:
        store = self._store()
        if await store.has_users():
            raise AuthSetupCompleteError(
                "The first local user has already been created."
            )
        user = self._user_record(
            request.username, request.password, UserRole.ADMIN, initial_admin=True
        )
        try:
            await store.insert_user(user)
        except UsernameTakenError as e:
            if await store.has_users():
                raise AuthSetupCompleteError(
                    "The first local user has already been created."
                ) from e
            raise UserConflictError("A user with that username already exists.") from e
        return _view(user)

    async def login(self, request: LoginRequest) -> LoginView:
        store = self._store()
        user = await store.find_user_by_username_key(username_key(request.username))
        valid = False
        if user is None:
            verify_password(
                request.password,
                salt_hex=_DUMMY_SALT.hex(),
                digest_hex=self._dummy_digest_hex,
                iterations=self.password_iterations,
            )
        else:
            valid = (
                user.password_algorithm == PASSWORD_HASH_ALGORITHM
                and verify_password(
                    request.password,
                    salt_hex=user.password_salt,
                    digest_hex=user.password_hash,
                    iterations=user.password_iterations,
                )
            )
        if not valid or user is None or user.disabled:
            raise InvalidCredentialsError("Invalid username or password.")

        token = secrets.token_urlsafe(32)
        created_at = _now()
        expires_at = created_at + datetime.timedelta(seconds=self.session_ttl_seconds)
        await store.insert_session(
            StoredSession(
                token_hash=hash_session_token(token),
                user_id=user.id,
                created_at=created_at,
                expires_at=expires_at,
            )
        )
        return LoginView(
            user=_view(user), session_token=token, expires_at=_iso(expires_at)
        )

    async def authenticate(self, session_token: str | None) -> UserView | None:
        """Resolve a session, returning None for missing, expired, unknown, or disabled sessions."""
        if session_token is None or not session_token or self.store is None:
            return None
        session = await self.store.find_session(hash_session_token(session_token))
        if session is None or _as_utc(session.expires_at) <= _now():
            return None
        user = await self.store.get_user(session.user_id)
        return _view(user) if user is not None and not user.disabled else None

    async def require_user(self, session_token: str | None) -> UserView | None:
        """Require identity only when enforcement is enabled."""
        principal = await self.authenticate(session_token)
        if self.enforcement_enabled and principal is None:
            raise AuthenticationRequiredError(
                "A valid authenticated session is required."
            )
        return principal

    async def logout(self, session_token: str) -> LogoutView:
        store = self._store()
        return LogoutView(
            revoked=await store.delete_session(hash_session_token(session_token))
        )

    async def create_user(
        self, request: UserCreateRequest, actor: UserView | None = None
    ) -> UserView:
        self.check_permission(actor, Permission.ADMINISTER)
        store = self._store()
        user = self._user_record(request.username, request.password, request.role)
        try:
            await store.insert_user(user)
        except UsernameTakenError as e:
            raise UserConflictError("A user with that username already exists.") from e
        return _view(user)

    async def list_users(self, actor: UserView | None = None) -> UserList:
        self.check_permission(actor, Permission.ADMINISTER)
        return UserList(
            users=[_view(user) for user in await self._store().list_users()]
        )

    async def set_user_disabled(
        self,
        user_id: str,
        disabled: bool = True,
        actor: UserView | None = None,
    ) -> UserView:
        self.check_permission(actor, Permission.ADMINISTER)
        store = self._store()
        target = await store.get_user(user_id)
        if target is None:
            raise UserNotFoundError("The user does not exist.")
        if disabled and target.role is UserRole.ADMIN:
            active_admins = [
                user for user in await store.list_users()
                if user.role is UserRole.ADMIN and not user.disabled
            ]
            if len(active_admins) == 1 and active_admins[0].id == target.id:
                raise UserConflictError(
                    "The last active administrator cannot be disabled."
                )
        user = await store.set_user_disabled(user_id, disabled)
        if user is None:
            raise UserNotFoundError("The user does not exist.")
        if disabled:
            await store.delete_user_sessions(user_id)
        return _view(user)

    async def disable_user(
        self, user_id: str, actor: UserView | None = None
    ) -> UserView:
        return await self.set_user_disabled(user_id, True, actor)

    def check_permission(
        self, principal: UserView | None, permission: Permission | str
    ) -> None:
        require_permission(principal, permission, enforcement_enabled=self.enforcement_enabled)

    def allows(self, principal: UserView | None, permission: Permission | str) -> bool:
        return has_permission(
            principal, permission, enforcement_enabled=self.enforcement_enabled
        )

    def _store(self) -> AuthStore:
        if self.store is None:
            raise AuthNotConfiguredError("Local authentication is not configured.")
        return self.store

    def _user_record(
        self,
        username: str,
        password: SecretStr,
        role: UserRole,
        *,
        initial_admin: bool = False,
    ) -> StoredUser:
        salt_hex, digest_hex = hash_password(
            password, iterations=self.password_iterations
        )
        normalized_username = username.strip()
        return StoredUser(
            id=str(uuid.uuid4()),
            username=normalized_username,
            username_key=username_key(normalized_username),
            role=role,
            password_algorithm=PASSWORD_HASH_ALGORITHM,
            password_iterations=self.password_iterations,
            password_salt=salt_hex,
            password_hash=digest_hex,
            disabled=False,
            created_at=_now(),
            initial_admin=initial_admin,
        )


AuthenticationService = AuthService


def _view(user: StoredUser) -> UserView:
    return UserView(
        id=user.id,
        username=user.username,
        role=user.role,
        disabled=user.disabled,
        created_at=_iso(user.created_at),
    )
