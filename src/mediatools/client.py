from __future__ import annotations

import types
import typing
from urllib.parse import quote

import httpx

from .application.errors import DirectoryNotIndexedError, GalleryError
from .contracts import (
    AuthStatus,
    ConflictScanResult,
    ContentMetadata,
    ContentMetadataUpdate,
    ContentWatchUpdate,
    DirectoryPage,
    DuplicateResolveRequest,
    DuplicateResolveResult,
    ErrorResponse,
    GalleryHistoryPage,
    GalleryIssue,
    GalleryIssueList,
    GalleryIssueResolveRequest,
    GalleryRollbackResult,
    HealthDashboard,
    ItemRename,
    LibraryAdded,
    LibraryAddRequest,
    LibraryList,
    LibraryRemoved,
    LibraryView,
    MovedItem,
    MovedItems,
    MoveItemsRequest,
    PathList,
    PlaylistAdded,
    PlaylistAddRequest,
    PlaylistCreateRequest,
    PlaylistList,
    PlaylistSummary,
    PlaylistView,
    RemovedItem,
    RemovedItems,
    RemoveItemsRequest,
    RenameItemsRequest,
    RestoredItems,
    RestoreItemsRequest,
    SettingsUpdate,
    SettingsView,
    UserCreateRequest,
    UserList,
    UserRole,
    UserView,
)

__all__ = ["GalleryClient", "GalleryClientError"]


class GalleryClientError(GalleryError):
    '''Unexpected error response from the gallery API.'''

    def __init__(self, status_code: int, detail: str):
        super().__init__(f"HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class GalleryClient:
    '''Typed HTTP client for the gallery JSON API under `/api`.'''

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float = 10.0,
        headers: typing.Mapping[str, str] | None = None,
        http_client: httpx.Client | None = None,
    ):
        if http_client is None:
            if base_url is None:
                raise ValueError("Either base_url or http_client must be provided.")
            http_client = httpx.Client(base_url=base_url, timeout=timeout, headers=headers)
        self._http = http_client

    def get_directory(self, rel_path: str = ".", *, flatten: bool = False) -> DirectoryPage:
        '''Get a gallery path, optionally with every file below it instead of only direct children.'''
        params = {"flatten": "true"} if flatten else None
        response = self._http.get(f"/api/directory/{quote(rel_path)}", params=params)
        if response.status_code == 404:
            raise DirectoryNotIndexedError(self._detail(response))
        return DirectoryPage.model_validate(self._ok(response).json())

    def list_directories(self) -> list[str]:
        '''List all indexed directories as gallery paths.'''
        return PathList.model_validate(self._ok(self._http.get("/api/directories")).json()).paths

    def list_videos(self) -> list[str]:
        '''List all indexed videos as gallery paths.'''
        return PathList.model_validate(self._ok(self._http.get("/api/videos")).json()).paths

    def move_items(self, paths: typing.Sequence[str], dest: str) -> list[MovedItem]:
        '''Move files or folders to another gallery folder. Nothing moves on disk.'''
        request = MoveItemsRequest(paths=list(paths), dest=dest)
        return MovedItems.model_validate(self._ok(self._http.post("/api/gallery/move", json=request.model_dump())).json()).items

    def rename_item(self, path: str, name: str) -> MovedItem:
        '''Rename a file or folder in the gallery. Its name on disk stays the same.'''
        request = RenameItemsRequest(renames=[ItemRename(path=path, name=name)])
        return MovedItems.model_validate(self._ok(self._http.post("/api/gallery/rename", json=request.model_dump())).json()).items[0]

    def remove_items(self, paths: typing.Sequence[str]) -> list[RemovedItem]:
        '''Take files or folders out of the gallery. Nothing is deleted on disk.'''
        request = RemoveItemsRequest(paths=list(paths))
        return RemovedItems.model_validate(self._ok(self._http.post("/api/gallery/remove", json=request.model_dump())).json()).items

    def restore_items(self, ids: typing.Sequence[str]) -> list[str]:
        '''Bring removed items back, and return their gallery paths.'''
        request = RestoreItemsRequest(ids=list(ids))
        return RestoredItems.model_validate(self._ok(self._http.post("/api/gallery/restore", json=request.model_dump())).json()).paths

    def gallery_history(self, *, limit: int = 100, offset: int = 0) -> GalleryHistoryPage:
        '''List persisted gallery changes, newest first.'''
        response = self._http.get("/api/gallery/history", params={"limit": limit, "offset": offset})
        return GalleryHistoryPage.model_validate(self._ok(response).json())

    def rollback_gallery(self, history_id: str) -> GalleryRollbackResult:
        '''Restore an exact pre-change gallery state, if nothing has changed since it was recorded.'''
        response = self._http.post(f"/api/gallery/history/{quote(history_id, safe='')}/rollback")
        return GalleryRollbackResult.model_validate(self._ok(response).json())

    def gallery_issues(
        self, *, state: typing.Literal["active", "ignored", "resolved"] | None = None,
        limit: int = 500, offset: int = 0,
    ) -> GalleryIssueList:
        '''List persisted storage and duplicate conflicts.'''
        params: dict[str, str | int] = {"limit": limit, "offset": offset}
        if state is not None:
            params["state"] = state
        return GalleryIssueList.model_validate(
            self._ok(self._http.get("/api/gallery/issues", params=params)).json()
        )

    def scan_gallery_issues(self) -> ConflictScanResult:
        '''Persistently scan the complete gallery for missing files, symlinks, unavailable libraries, and duplicates.'''
        return ConflictScanResult.model_validate(
            self._ok(self._http.post("/api/gallery/issues/scan")).json()
        )

    def resolve_gallery_issue(self, issue_id: str, resolution: str = "Resolved manually.") -> GalleryIssue:
        request = GalleryIssueResolveRequest(resolution=resolution)
        response = self._http.post(
            f"/api/gallery/issues/{quote(issue_id, safe='')}/resolve", json=request.model_dump()
        )
        return GalleryIssue.model_validate(self._ok(response).json())

    def resolve_duplicate(self, issue_id: str, keep_entry_id: str) -> DuplicateResolveResult:
        '''Keep one duplicate in the gallery and remove the other gallery entries without deleting disk files.'''
        request = DuplicateResolveRequest(keep_entry_id=keep_entry_id)
        response = self._http.post(
            f"/api/gallery/duplicates/{quote(issue_id, safe='')}/resolve", json=request.model_dump()
        )
        return DuplicateResolveResult.model_validate(self._ok(response).json())

    def health(self, *, refresh: bool = False) -> HealthDashboard:
        '''Get a persisted storage-health dashboard, optionally taking a fresh snapshot.'''
        return HealthDashboard.model_validate(
            self._ok(self._http.get("/api/health", params={"refresh": str(refresh).lower()})).json()
        )

    def get_content_metadata(self, content_hash: str) -> ContentMetadata:
        return ContentMetadata.model_validate(
            self._ok(self._http.get(f"/api/media-metadata/{quote(content_hash, safe='')}")).json()
        )

    def update_content_metadata(
        self, content_hash: str, change: ContentMetadataUpdate, *, expected_revision: int | None = None,
    ) -> ContentMetadata:
        params = {} if expected_revision is None else {"expected_revision": expected_revision}
        response = self._http.patch(
            f"/api/media-metadata/{quote(content_hash, safe='')}",
            params=params,
            json=change.model_dump(mode="json", exclude_unset=True),
        )
        return ContentMetadata.model_validate(self._ok(response).json())

    def update_watch_state(
        self, content_hash: str, change: ContentWatchUpdate,
    ) -> ContentMetadata:
        response = self._http.post(
            f"/api/media-metadata/{quote(content_hash, safe='')}/watch",
            json=change.model_dump(mode="json"),
        )
        return ContentMetadata.model_validate(self._ok(response).json())

    def auth_status(self) -> AuthStatus:
        return AuthStatus.model_validate(self._ok(self._http.get("/api/auth/status")).json())

    def bootstrap_user(self, username: str, password: str) -> UserView:
        response = self._http.post(
            "/api/auth/bootstrap", json={"username": username, "password": password}
        )
        return UserView.model_validate(self._ok(response).json())

    def login(self, username: str, password: str) -> UserView:
        response = self._http.post(
            "/api/auth/login", json={"username": username, "password": password}
        )
        return UserView.model_validate(self._ok(response).json())

    def logout(self) -> bool:
        return bool(self._ok(self._http.post("/api/auth/logout")).json()["revoked"])

    def list_users(self) -> list[UserView]:
        return UserList.model_validate(
            self._ok(self._http.get("/api/auth/users")).json()
        ).users

    def create_user(
        self, username: str, password: str, role: UserRole = UserRole.VIEWER,
    ) -> UserView:
        request = UserCreateRequest(username=username, password=password, role=role)
        response = self._http.post("/api/auth/users", json=request.model_dump(mode="json"))
        return UserView.model_validate(self._ok(response).json())

    def list_libraries(self) -> list[LibraryView]:
        '''List the libraries with their folders and index totals.'''
        return LibraryList.model_validate(self._ok(self._http.get("/api/libraries")).json()).items

    def add_library(
        self, path: str, name: str | None = None, *, scan: bool = True, thumbnails: bool = False,
    ) -> LibraryAdded:
        '''Make a folder on the server a library, queueing jobs that index it.'''
        request = LibraryAddRequest(path=path, name=name, scan=scan, thumbnails=thumbnails)
        response = self._http.post("/api/libraries", json=request.model_dump())
        return LibraryAdded.model_validate(self._ok(response).json())

    def remove_library(self, name: str) -> LibraryRemoved:
        '''Remove a library from the index; its files are not touched.'''
        response = self._http.delete(f"/api/libraries/{quote(name, safe='')}")
        return LibraryRemoved.model_validate(self._ok(response).json())

    def list_playlists(self, contains: str | None = None) -> list[PlaylistSummary]:
        '''List playlists, most recently changed first; `contains` is a video hash to look for in each.'''
        response = self._http.get("/api/playlists", params={} if contains is None else {"contains": contains})
        return PlaylistList.model_validate(self._ok(response).json()).items

    def get_playlist(self, playlist_id: str) -> PlaylistView:
        '''Get a playlist with its videos in playback order.'''
        return PlaylistView.model_validate(self._ok(self._http.get(f"/api/playlists/{quote(playlist_id, safe='')}")).json())

    def create_playlist(self, name: str, paths: typing.Sequence[str] = (), *, description: str = "") -> PlaylistSummary:
        '''Create a playlist from gallery paths of videos, or of folders to add every video beneath them.'''
        request = PlaylistCreateRequest(name=name, description=description, paths=list(paths))
        return PlaylistSummary.model_validate(self._ok(self._http.post("/api/playlists", json=request.model_dump())).json())

    def add_to_playlist(self, playlist_id: str, paths: typing.Sequence[str]) -> PlaylistAdded:
        '''Append videos (or all videos beneath folders) that aren't in the playlist yet.'''
        request = PlaylistAddRequest(paths=list(paths))
        response = self._http.post(f"/api/playlists/{quote(playlist_id, safe='')}/items", json=request.model_dump())
        return PlaylistAdded.model_validate(self._ok(response).json())

    def get_settings(self) -> SettingsView:
        '''Get the site settings and their defaults.'''
        return SettingsView.model_validate(self._ok(self._http.get("/api/settings")).json())

    def update_settings(self, **changes: typing.Any) -> SettingsView:
        '''Change the given site settings, e.g. `max_clip_duration=30`; None restores a default.'''
        body = SettingsUpdate(**changes).model_dump(exclude_unset=True)
        if key := body.get("gemini_api_key"):
            body["gemini_api_key"] = key.get_secret_value()
        return SettingsView.model_validate(self._ok(self._http.patch("/api/settings", json=body)).json())

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> typing.Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: types.TracebackType | None,
    ) -> None:
        self.close()

    @classmethod
    def _ok(cls, response: httpx.Response) -> httpx.Response:
        if response.is_error:
            raise GalleryClientError(response.status_code, cls._detail(response))
        return response

    @staticmethod
    def _detail(response: httpx.Response) -> str:
        try:
            return ErrorResponse.model_validate(response.json()).detail
        except ValueError:
            return response.text
