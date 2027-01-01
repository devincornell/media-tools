from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Response
from fastapi.responses import FileResponse

from mediatools.contracts import ErrorResponse, JobAccepted
from mediatools.contracts.editor import (
    AudioList,
    EditorMedia,
    EffectCatalog,
    ProjectAdded,
    ProjectAddRequest,
    ProjectCreateRequest,
    ProjectList,
    ProjectRenameRequest,
    ProjectRenderRequest,
    ProjectSaved,
    ProjectSaveRequest,
    ProjectSummary,
    ProjectView,
    StillRequest,
    Waveform,
)

from ..dependencies import EditorDep
from ..settings import TEMPLATES_DIR

router = APIRouter(tags=["editor"])
api = "/api/editor"

_NOT_FOUND: dict[int | str, dict[str, Any]] = {404: {"model": ErrorResponse}}
_INVALID: dict[int | str, dict[str, Any]] = {**_NOT_FOUND, 422: {"model": ErrorResponse}}
_CONFLICT: dict[int | str, dict[str, Any]] = {**_INVALID, 409: {"model": ErrorResponse}}


@router.get("/editor", include_in_schema=False)
async def projects_page() -> FileResponse:
    return FileResponse(TEMPLATES_DIR / "projects.html", media_type="text/html")


@router.get("/editor/{project_id}", include_in_schema=False)
async def editor_page() -> FileResponse:
    return FileResponse(TEMPLATES_DIR / "editor.html", media_type="text/html")


@router.get(f"{api}/projects")
async def list_projects(editor: EditorDep) -> ProjectList:
    return await editor.list_all()


@router.post(f"{api}/projects", status_code=201, responses=_INVALID)
async def create_project(body: ProjectCreateRequest, editor: EditorDep) -> ProjectSummary:
    '''Create a project, optionally with whole videos as its first clips.'''
    return await editor.create(body)


@router.get(f"{api}/projects/{{project_id}}", responses=_NOT_FOUND)
async def get_project(project_id: str, editor: EditorDep) -> ProjectView:
    return await editor.get(project_id)


@router.put(f"{api}/projects/{{project_id}}", responses=_CONFLICT)
async def save_project(project_id: str, body: ProjectSaveRequest, editor: EditorDep) -> ProjectSaved:
    '''Replace the project's contents; pass the `revision` you loaded to avoid overwriting someone else's change.'''
    return await editor.save(project_id, body)


@router.patch(f"{api}/projects/{{project_id}}", responses=_CONFLICT)
async def rename_project(project_id: str, body: ProjectRenameRequest, editor: EditorDep) -> ProjectSummary:
    return await editor.rename(project_id, body)


@router.delete(f"{api}/projects/{{project_id}}", status_code=204, responses=_NOT_FOUND)
async def delete_project(project_id: str, editor: EditorDep) -> None:
    '''Delete a project. Its videos, and videos rendered from it, are not touched.'''
    await editor.delete(project_id)


@router.post(f"{api}/projects/{{project_id}}/duplicate", status_code=201, responses=_NOT_FOUND)
async def duplicate_project(project_id: str, editor: EditorDep) -> ProjectSummary:
    return await editor.duplicate(project_id)


@router.post(f"{api}/projects/{{project_id}}/clips", responses=_CONFLICT)
async def add_project_clips(project_id: str, body: ProjectAddRequest, editor: EditorDep) -> ProjectAdded:
    '''Append whole videos, or every video beneath folders, as clips.'''
    return await editor.add(project_id, body)


@router.post(f"{api}/projects/{{project_id}}/render", status_code=202, responses=_CONFLICT)
async def render_project(project_id: str, body: ProjectRenderRequest, editor: EditorDep) -> JobAccepted:
    '''Queue a job that renders the project into an MP4.'''
    job = await editor.render(project_id, body)
    return JobAccepted(job_id=job.id, status=job.status.value, status_url=f"/v1/jobs/{job.id}")


@router.get(f"{api}/media", responses=_NOT_FOUND)
async def browse_media(
    editor: EditorDep,
    path: Annotated[str, Query(description="Gallery folder; `.` for the list of libraries.")] = ".",
    query: Annotated[str, Query(max_length=200, description="Search all videos beneath the folder for these words instead.")] = "",
) -> EditorMedia:
    '''Folders and videos to make clips from.'''
    return await editor.browse(path, query)


@router.get(f"{api}/audio")
async def list_audio(editor: EditorDep) -> AudioList:
    '''Every audio file in the gallery.'''
    return await editor.audio_files()


@router.get(f"{api}/audio/{{entry_id}}/waveform", responses=_NOT_FOUND)
async def audio_waveform(entry_id: str, editor: EditorDep) -> Waveform:
    return await editor.audio_waveform(entry_id)


@router.get(f"{api}/videos/{{file_hash}}/waveform", responses=_NOT_FOUND)
async def video_waveform(file_hash: str, editor: EditorDep) -> Waveform:
    return await editor.video_waveform(file_hash)


@router.get(f"{api}/videos/{{file_hash}}/frame", response_class=Response, responses=_NOT_FOUND)
async def video_frame(
    file_hash: str,
    editor: EditorDep,
    at: Annotated[float, Query(ge=0, allow_inf_nan=False, description="Seconds.")],
    height: Annotated[int, Query(ge=32, le=1080, multiple_of=2)] = 64,
) -> Response:
    '''A small picture of one moment of a video. It never changes, as the hash identifies the content.'''
    return Response(
        await editor.picture(file_hash, at, height), media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.get(f"{api}/effects")
async def list_effects(editor: EditorDep) -> EffectCatalog:
    '''Built-in effects, and saved ffstudio graphs that can be used as one.'''
    return await editor.effects()


@router.post(f"{api}/still", response_class=Response, responses=_INVALID)
async def render_still(body: StillRequest, editor: EditorDep) -> Response:
    '''One frame of a clip with all of its effects, exactly as ffmpeg renders them.'''
    return Response(await editor.still(body), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
