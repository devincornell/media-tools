from __future__ import annotations

import dataclasses
import datetime
from pathlib import Path
from typing import Protocol

from ..contracts import TelemetryDashboard, TelemetryEvent
from .errors import PathOutsideRootError
from .paths import resolve_under_root


class TelemetryStore(Protocol):
    async def record(
        self,
        event: TelemetryEvent,
        directory_path: str,
        received_at: datetime.datetime,
    ) -> bool: ...

    async def summary(
        self,
        since: datetime.datetime | None,
        days: int,
        limit: int,
        generated_at: datetime.datetime,
    ) -> TelemetryDashboard: ...


@dataclasses.dataclass(frozen=True)
class TelemetryService:
    """Validates browser playback events and exposes aggregate playback analytics."""

    root_path: Path
    store: TelemetryStore

    async def record(self, event: TelemetryEvent) -> bool:
        path = resolve_under_root(self.root_path, event.video_path).relative_to(
            self.root_path
        )
        if not path.parts:
            raise PathOutsideRootError(
                "A telemetry event must identify a file inside the gallery"
            )
        directory = path.parent.as_posix()
        normalized = event.model_copy(update={"video_path": path.as_posix()})
        return await self.store.record(
            normalized,
            directory,
            datetime.datetime.now(datetime.UTC),
        )

    async def dashboard(self, days: int = 30, limit: int = 100) -> TelemetryDashboard:
        now = datetime.datetime.now(datetime.UTC)
        since = now - datetime.timedelta(days=days)
        return await self.store.summary(since, days, limit, now)
