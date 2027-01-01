from __future__ import annotations

import enum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints


class UserRole(enum.StrEnum):
    VIEWER = "viewer"
    ORGANIZER = "organizer"
    ADMIN = "admin"


class Permission(enum.StrEnum):
    VIEW = "view"
    ORGANIZE = "organize"
    ADMINISTER = "administer"


Username = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^\S(?:.*\S)?$",
    ),
    Field(
        description="Local display name used to sign in. Names are case-insensitive."
    ),
]
Password = Annotated[
    SecretStr,
    Field(
        min_length=8,
        max_length=1024,
        description="The password is stored only as a salted PBKDF2-SHA256 hash.",
    ),
]


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BootstrapRequest(_Contract):
    username: Username
    password: Password


class LoginRequest(_Contract):
    username: Username
    password: Password


class UserCreateRequest(_Contract):
    username: Username
    password: Password
    role: Annotated[
        UserRole, Field(description="Permissions granted to the new local user.")
    ] = UserRole.VIEWER


class UserView(_Contract):
    id: Annotated[
        str, Field(description="Stable, opaque identifier for the local user.")
    ]
    username: Annotated[
        str, Field(description="Display name shown by the user interface.")
    ]
    role: Annotated[
        UserRole, Field(description="Permission level granted to the user.")
    ]
    disabled: Annotated[
        bool, Field(description="Whether the account can sign in and use sessions.")
    ]
    created_at: Annotated[str, Field(description="UTC creation time in ISO 8601 form.")]


class UserList(_Contract):
    users: Annotated[
        list[UserView], Field(description="Local users sorted by username.")
    ]


class LoginView(_Contract):
    user: Annotated[UserView, Field(description="The authenticated account.")]
    session_token: Annotated[
        str,
        Field(
            min_length=32,
            description="Opaque bearer credential. It is shown once at login and is stored only as a digest.",
        ),
    ]
    expires_at: Annotated[
        str, Field(description="UTC expiration time of the session in ISO 8601 form.")
    ]


class LogoutView(_Contract):
    revoked: Annotated[
        bool, Field(description="Whether a matching active session was revoked.")
    ]


class AuthStatus(_Contract):
    configured: Annotated[
        bool, Field(description="Whether a local authentication store is configured.")
    ]
    enforcement_enabled: Annotated[
        bool,
        Field(
            description="Whether callers are expected to require an authenticated user."
        ),
    ]
    setup_required: Annotated[
        bool, Field(description="Whether the configured store has no users yet.")
    ]
