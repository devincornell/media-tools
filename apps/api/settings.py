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


class OldSettings(pydantic.BaseModel):
    '''Settings that used to be environment variables. They are imported into a database the first time it is opened
    and ignored afterwards.'''

    site_root_path: Path | None = None  # becomes the first library
    site_thumb_path: Path | None = None
    site_max_clip_duration: float | None = None
    site_copy_source_roots: list[Path] | None = None
    site_worker_concurrency: int | None = None
    site_job_lease_seconds: float | None = None
    site_flow_cache_path: Path | None = None

    def names(self) -> list[str]:
        '''The variables that are set.'''
        return [name.upper() for name in OldSettings.model_fields if getattr(self, name) is not None]


class Settings(pydantic_settings.BaseSettings, OldSettings):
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

    @pydantic.field_validator(
        "gemini_api_key", "site_root_path", "site_thumb_path", "site_flow_cache_path",
        "site_max_clip_duration", "site_worker_concurrency", "site_job_lease_seconds", mode="before",
    )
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
    old_settings: OldSettings = dataclasses.field(default_factory=OldSettings)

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
            old_settings=OldSettings(**{name: getattr(settings, name) for name in OldSettings.model_fields}),
        )
