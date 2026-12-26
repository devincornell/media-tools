from __future__ import annotations

import asyncio
import datetime
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from apps.api.dependencies import get_telemetry, refresh_shared_state
from apps.api.main import create_app
from mediatools.application import Libraries, PathOutsideRootError, TelemetryService
from mediatools.contracts import (
    PathTelemetrySummary,
    TelemetryDashboard,
    TelemetryEvent,
    TelemetryOverview,
    VideoTelemetrySummary,
)


class FakeTelemetryStore:
    def __init__(self) -> None:
        self.events: list[tuple[TelemetryEvent, str, datetime.datetime]] = []
        self.summary_args: (
            tuple[datetime.datetime | None, int, int, datetime.datetime] | None
        ) = None

    async def record(
        self,
        event: TelemetryEvent,
        directory_path: str,
        received_at: datetime.datetime,
    ) -> bool:
        self.events.append((event, directory_path, received_at))
        return True

    async def summary(
        self,
        since: datetime.datetime | None,
        days: int,
        limit: int,
        generated_at: datetime.datetime,
    ) -> TelemetryDashboard:
        self.summary_args = (since, days, limit, generated_at)
        now = generated_at
        return TelemetryDashboard(
            generated_at=now,
            since=since,
            days=days,
            overview=TelemetryOverview(
                watch_seconds=42.0,
                play_count=2,
                session_count=1,
                viewer_count=1,
                completion_count=1,
                seek_count=3,
                error_count=0,
                video_count=1,
                directory_count=1,
            ),
            videos=[
                VideoTelemetrySummary(
                    video_path="gallery/trip/beach.mp4",
                    video_title="Beach",
                    directory_path="gallery/trip",
                    watch_seconds=42.0,
                    play_count=2,
                    session_count=1,
                    viewer_count=1,
                    completion_count=1,
                    completion_rate=1.0,
                    average_watch_seconds=42.0,
                    seek_count=3,
                    error_count=0,
                    last_watched_at=now,
                ),
            ],
            paths=[
                PathTelemetrySummary(
                    path="gallery/trip",
                    watch_seconds=42.0,
                    play_count=2,
                    session_count=1,
                    viewer_count=1,
                    completion_count=1,
                    average_watch_seconds=42.0,
                    video_count=1,
                    seek_count=3,
                    error_count=0,
                    last_watched_at=now,
                ),
            ],
            daily=[],
        )


def event(video_path: str = "gallery/trip/beach.mp4") -> TelemetryEvent:
    return TelemetryEvent(
        event_id="event-1",
        session_id="session-1",
        viewer_id="viewer-1",
        video_path=video_path,
        video_title="Beach",
        player="gallery",
        event_type="play",
        occurred_at=datetime.datetime.now(datetime.UTC),
        viewport_width=1280,
        viewport_height=720,
    )


@pytest.fixture
def store() -> FakeTelemetryStore:
    return FakeTelemetryStore()


@pytest.fixture
def service(tmp_path: Path, store: FakeTelemetryStore) -> TelemetryService:
    root = tmp_path / "gallery"
    root.mkdir()
    return TelemetryService(libraries=Libraries.of(gallery=root), store=store)


@pytest.fixture
def client(service: TelemetryService) -> TestClient:
    app = create_app()
    app.dependency_overrides[refresh_shared_state] = lambda: None
    app.dependency_overrides[get_telemetry] = lambda: service
    return TestClient(app)


def test_service_normalizes_path_and_derives_directory(
    service: TelemetryService,
    store: FakeTelemetryStore,
):
    assert asyncio.run(service.record(event("gallery/trip/other/../beach.mp4")))
    stored, directory, received_at = store.events[0]
    assert stored.video_path == "gallery/trip/beach.mp4"
    assert directory == "gallery/trip"
    assert received_at.tzinfo == datetime.UTC


@pytest.mark.parametrize("path", [".", "gallery", "../outside.mp4", "/tmp/outside.mp4"])
def test_service_rejects_non_file_or_outside_paths(
    service: TelemetryService, path: str
):
    with pytest.raises(PathOutsideRootError):
        asyncio.run(service.record(event(path)))


def test_summary_forwards_bounded_period(
    service: TelemetryService, store: FakeTelemetryStore
):
    dashboard = asyncio.run(service.dashboard(days=7, limit=25))
    assert dashboard.overview.watch_seconds == 42.0
    assert dashboard.videos[0].video_path == "gallery/trip/beach.mp4"
    assert store.summary_args is not None
    since, days, limit, generated_at = store.summary_args
    assert since is not None and generated_at - since == datetime.timedelta(days=7)
    assert (days, limit) == (7, 25)


def test_telemetry_http_endpoints(client: TestClient, store: FakeTelemetryStore):
    response = client.post(
        "/api/telemetry/events", json=event().model_dump(mode="json")
    )
    assert response.status_code == 202
    assert response.json() == {"accepted": True}
    assert len(store.events) == 1

    response = client.get("/api/telemetry/summary", params={"days": 7, "limit": 20})
    assert response.status_code == 200
    assert response.json()["overview"]["watch_seconds"] == 42.0
    assert response.json()["videos"][0]["directory_path"] == "gallery/trip"
    assert client.get("/api/telemetry/summary", params={"days": 0}).status_code == 422


def test_telemetry_http_rejects_escape(client: TestClient):
    response = client.post(
        "/api/telemetry/events",
        json=event("../outside.mp4").model_dump(mode="json"),
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "Not found"}


def test_telemetry_page_and_player_instrumentation(client: TestClient):
    page = client.get("/telemetry")
    assert page.status_code == 200
    assert "/api/telemetry/summary" not in page.text
    assert "/static/telemetry_dashboard.js" in page.text
    assert client.get("/static/telemetry.js").status_code == 200

    gallery = client.get("/static/telemetry.js").text
    assert "navigator.sendBeacon" in gallery
    assert "'session_end'" in gallery
    assert "watch_delta_seconds" in gallery
