from __future__ import annotations

import dataclasses
import typing
from pathlib import Path

import pydantic
import pydantic_settings

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"
# Same default as the optical flow script, so cached flow is shared between the app and the command line.
DEFAULT_FLOW_CACHE_PATH = Path("~/.cache/mediatools/optical_flow").expanduser()


class Settings(pydantic_settings.BaseSettings):
    model_config = pydantic_settings.SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    site_root_path: Path
    site_thumb_path: Path
    site_mongodb_url: str
    site_database_name: str
    site_port: int = 8000
    site_max_clip_duration: float = 0.0
    site_copy_source_roots: list[Path] = []
    site_run_worker: bool = True
    site_worker_concurrency: int = 4
    site_job_lease_seconds: float = 60.0
    site_flow_cache_path: Path = DEFAULT_FLOW_CACHE_PATH
    gemini_api_key: typing.Annotated[
        pydantic.SecretStr | None,
        pydantic.Field(description="Gemini API key used by the optional ffstudio AI features."),
    ] = None

    @pydantic.field_validator("gemini_api_key", mode="before")
    @classmethod
    def _empty_gemini_key_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


@dataclasses.dataclass(frozen=True)
class ServerConfig:
    root_path: Path
    thumb_path: Path
    max_clip_duration: float
    mongodb_url: str
    database_name: str
    copy_source_roots: tuple[Path, ...] = ()
    run_worker: bool = True
    worker_concurrency: int = 4
    job_lease_seconds: float = 60.0
    flow_cache_path: Path = DEFAULT_FLOW_CACHE_PATH
    gemini_api_key: pydantic.SecretStr | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> typing.Self:
        '''Resolve paths from settings, validating that they exist.'''
        paths = {
            "Root path": settings.site_root_path,
            "Thumbnail path": settings.site_thumb_path,
        }
        resolved = {label: path.resolve() for label, path in paths.items()}
        for label, path in resolved.items():
            if not path.exists():
                raise FileNotFoundError(f"{label} not found: {path}")
        copy_roots = tuple(p.resolve() for p in settings.site_copy_source_roots)
        for path in copy_roots:
            if not path.is_dir():
                raise FileNotFoundError(f"Copy source root not found: {path}")

        return cls(
            root_path=resolved["Root path"],
            thumb_path=resolved["Thumbnail path"],
            max_clip_duration=settings.site_max_clip_duration,
            mongodb_url=settings.site_mongodb_url,
            database_name=settings.site_database_name,
            copy_source_roots=copy_roots,
            run_worker=settings.site_run_worker,
            worker_concurrency=max(1, settings.site_worker_concurrency),
            job_lease_seconds=settings.site_job_lease_seconds,
            # Created on first use, so it need not exist yet.
            flow_cache_path=settings.site_flow_cache_path.expanduser().resolve(),
            gemini_api_key=settings.gemini_api_key,
        )
