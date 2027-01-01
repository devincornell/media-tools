from ...video.ffmpeg.filtergraph import FilterCatalog
from ..media_jobs.handlers import MediaJobDeps
from ..media_jobs.types import PROJECT_RENDER
from .render import ProjectRenderHandler
from .service import EditorService, ProjectStore


def build_editor_handlers(deps: MediaJobDeps, catalog: FilterCatalog) -> dict[str, ProjectRenderHandler]:
    return {PROJECT_RENDER: ProjectRenderHandler(deps, catalog)}


__all__ = ["EditorService", "ProjectRenderHandler", "ProjectStore", "build_editor_handlers"]
