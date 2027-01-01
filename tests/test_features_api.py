from __future__ import annotations

import datetime

from fastapi.testclient import TestClient

from apps.api.dependencies import (
    get_auth,
    get_content_metadata,
    get_gallery_history,
    refresh_shared_state,
)
from apps.api.main import create_app
from mediatools.application import AuthService, ContentMetadataService
from mediatools.contracts import (
    GalleryHistoryItem,
    GalleryHistoryPage,
    GalleryHistoryRecord,
    GalleryRollbackResult,
)
from tests.test_auth import MemoryAuthStore
from tests.test_backend_foundation import HistoryMemory, MetadataMemory


class HistoryAPI:
    def __init__(self) -> None:
        self.store = HistoryMemory()
        self.events: list[str] = []

    async def history(self, limit: int = 100, offset: int = 0) -> GalleryHistoryPage:
        items = [
            GalleryHistoryItem(
                id=item.id,
                action=item.action,
                description=item.description,
                entry_count=len(item.after),
                created_at=item.created_at,
                rolled_back_at=item.rolled_back_at,
                actor=item.actor,
                actor_id=item.actor_id,
            )
            for item in await self.store.list(limit, offset)
        ]
        return GalleryHistoryPage(items=items, total=await self.store.count())

    async def rollback(self, history_id: str) -> GalleryRollbackResult:
        self.events.append(history_id)
        record = await self.store.get(history_id)
        assert record is not None
        updated = record.model_copy(update={"rolled_back_at": datetime.datetime.now(datetime.UTC)})
        self.store.records[history_id] = updated
        return GalleryRollbackResult(
            history=GalleryHistoryItem(
                id=updated.id,
                action=updated.action,
                description=updated.description,
                entry_count=len(updated.after),
                created_at=updated.created_at,
                rolled_back_at=updated.rolled_back_at,
                actor=updated.actor,
                actor_id=updated.actor_id,
            ),
            restored_entries=len(record.before),
        )


def api_app() -> TestClient:
    app = create_app()
    app.dependency_overrides[refresh_shared_state] = lambda: None
    return TestClient(app)


def test_auth_bootstrap_cookie_roles_and_permission_boundaries() -> None:
    store = MemoryAuthStore()
    auth = AuthService(store=store, enforce=True, password_iterations=100_000)
    app = create_app()
    app.state.auth = auth
    app.dependency_overrides[refresh_shared_state] = lambda: None
    app.dependency_overrides[get_auth] = lambda: auth
    client = TestClient(app)

    assert client.post("/api/gallery/issues/scan").status_code == 401
    bootstrap = client.post(
        "/api/auth/bootstrap",
        json={"username": "admin", "password": "admin-password"},
    )
    assert bootstrap.status_code == 200
    assert bootstrap.json()["role"] == "admin"
    assert client.get("/api/auth/me").json()["username"] == "admin"

    viewer = client.post(
        "/api/auth/users",
        json={"username": "reader", "password": "reader-password", "role": "viewer"},
    )
    assert viewer.status_code == 201
    client.post("/api/auth/logout")
    assert client.post(
        "/api/auth/login",
        json={"username": "reader", "password": "reader-password"},
    ).status_code == 200
    assert client.get("/api/auth/users").status_code == 403
    assert client.post("/api/gallery/issues/scan").status_code == 403
    assert client.post(
        "/api/gallery/move", json={"paths": ["Library/a.mp4"], "dest": "Library/other"},
    ).status_code == 403


def test_optional_auth_preserves_single_user_routes() -> None:
    auth = AuthService(store=MemoryAuthStore(), enforce=False, password_iterations=100_000)
    app = create_app()
    app.state.auth = auth
    app.dependency_overrides[refresh_shared_state] = lambda: None
    client = TestClient(app)
    assert client.get("/api/auth/status").json()["enforcement_enabled"] is False
    assert client.get("/login").status_code == 200


def test_history_and_content_metadata_endpoints() -> None:
    history = HistoryAPI()
    record = GalleryHistoryRecord(
        id="event-1",
        action="rename",
        description="Renamed one file.",
        before=[],
        after=[],
        created_at=datetime.datetime.now(datetime.UTC),
        rolled_back_at=None,
        actor="admin",
        actor_id="user-1",
    )
    history.store.records[record.id] = record
    metadata = ContentMetadataService(MetadataMemory())
    app = create_app()
    app.dependency_overrides[refresh_shared_state] = lambda: None
    app.dependency_overrides[get_gallery_history] = lambda: history
    app.dependency_overrides[get_content_metadata] = lambda: metadata
    client = TestClient(app)

    page = client.get("/api/gallery/history")
    assert page.status_code == 200 and page.json()["items"][0]["actor"] == "admin"
    rolled = client.post(f"/api/gallery/history/{record.id}/rollback")
    assert rolled.status_code == 200 and rolled.json()["restored_entries"] == 0

    changed = client.patch(
        "/api/media-metadata/hash-a",
        json={"notes": "summer trip", "rating": 5, "tags": ["travel"], "chapters": [
            {"title": "Arrival", "start_seconds": 12.5},
        ]},
    )
    assert changed.status_code == 200
    assert changed.json()["chapters"][0]["title"] == "Arrival"
    watched = client.post(
        "/api/media-metadata/hash-a/watch",
        json={"resume_position_seconds": 42, "watch_state": "watching", "completed": False},
    )
    assert watched.status_code == 200 and watched.json()["resume_position_seconds"] == 42


def test_feature_pages_expose_requested_workflows() -> None:
    client = api_app()
    insights = client.get("/insights")
    security = client.get("/security")
    gallery = client.get("/login")
    assert all(response.status_code == 200 for response in (insights, security, gallery))
    assert "Duplicate management" in insights.text
    assert "Gallery history" in insights.text
    assert "Viewer" in security.text
    assert "Create the first administrator" in gallery.text
