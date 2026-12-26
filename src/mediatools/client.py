from __future__ import annotations

import types
import typing
from urllib.parse import quote

import httpx

from .application.errors import DirectoryNotIndexedError, GalleryError
from .contracts import (
    DirectoryPage,
    ErrorResponse,
    LibraryAdded,
    LibraryAddRequest,
    LibraryList,
    LibraryRemoved,
    LibraryView,
    PathList,
    SettingsUpdate,
    SettingsView,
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

    def get_directory(self, rel_path: str = ".") -> DirectoryPage:
        '''Get the page data for a gallery path (`<library>/<folder>`), or `.` for the list of libraries.'''
        response = self._http.get(f"/api/directory/{quote(rel_path)}")
        if response.status_code == 404:
            raise DirectoryNotIndexedError(self._detail(response))
        return DirectoryPage.model_validate(self._ok(response).json())

    def list_directories(self) -> list[str]:
        '''List all indexed directories as gallery paths.'''
        return PathList.model_validate(self._ok(self._http.get("/api/directories")).json()).paths

    def list_videos(self) -> list[str]:
        '''List all indexed videos as gallery paths.'''
        return PathList.model_validate(self._ok(self._http.get("/api/videos")).json()).paths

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
