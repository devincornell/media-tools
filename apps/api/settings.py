'''How to start the server: which database to open, and what only makes sense per process.

Everything else is a site setting, stored in the database and changed in Admin.
'''
from __future__ import annotations

import dataclasses
import typing
from pathlib import Path

import pydantic
import pydantic_settings

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"


class Settings(pydantic_settings.BaseSettings):
    model_config = pydantic_settings.SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    site_mongodb_url: str
    site_database_name: str
    site_port: int = 8000
    site_run_worker: bool = True
    site_allowed_roots: typing.Annotated[
        list[Path],
        pydantic.Field(validation_alias=pydantic.AliasChoices("site_allowed_roots", "site_library_roots")),
    ] = []
    gemini_api_key: typing.Annotated[
        pydantic.SecretStr | None,
        pydantic.Field(description="Used when no Gemini API key is stored in the site settings."),
    ] = None

    @pydantic.field_validator("gemini_api_key", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


@dataclasses.dataclass(frozen=True)
class ServerConfig:
    mongodb_url: str
    database_name: str
    allowed_roots: tuple[Path, ...] = (Path("/"),)  # libraries and folder settings must be inside one of these
    run_worker: bool = True
    gemini_api_key: pydantic.SecretStr | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> typing.Self:
        allowed = [p.expanduser().resolve() for p in settings.site_allowed_roots]
        for path in allowed:
            if not path.is_dir():
                raise FileNotFoundError(f"SITE_ALLOWED_ROOTS: folder not found: {path}")
        return cls(
            mongodb_url=settings.site_mongodb_url,
            database_name=settings.site_database_name,
            allowed_roots=tuple(allowed) or (Path("/"),),
            run_worker=settings.site_run_worker,
            gemini_api_key=settings.gemini_api_key,
        )
