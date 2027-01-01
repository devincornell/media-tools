REINDEX = "media.reindex.v1"
THUMBNAILS = "media.thumbnails.v1"
CLEANUP = "media.cleanup.v1"
CONVERT_MP4 = "media.convert_mp4.v1"
MOVE = "media.move_rescan.v1"
MOVE_ITEM = "media.move_item.v1"
DELETE_ITEM = "media.delete_item.v1"
MONTAGE = "media.montage.v1"
COMPILATION = "media.compilation.v1"
OPTICAL_FLOW = "media.optical_flow.v1"
TRANSCRIBE = "media.transcribe.v1"
APPLY_LAYOUT = "media.apply_layout.v1"
STUDIO_RENDER = "studio.render.v1"
PROJECT_RENDER = "editor.render.v1"

KIND_BY_TYPE = {
    REINDEX: "reindex",
    THUMBNAILS: "thumbnails",
    CLEANUP: "cleanup",
    CONVERT_MP4: "convert_mp4",
    MOVE: "move",
    MOVE_ITEM: "move_item",
    DELETE_ITEM: "delete_item",
    MONTAGE: "montage",
    COMPILATION: "compilation",
    OPTICAL_FLOW: "optical_flow",
    TRANSCRIBE: "transcribe",
    APPLY_LAYOUT: "apply_layout",
    STUDIO_RENDER: "studio",
    PROJECT_RENDER: "project",
}
TYPE_BY_KIND = {kind: job_type for job_type, kind in KIND_BY_TYPE.items()}
