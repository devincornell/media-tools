# Importing a submodule binds its name on this package. Load `filtergraph` before the star import, so the
# `filtergraph()` function from `core` keeps the name; the subpackage stays importable by its full path.
from . import filtergraph as _filtergraph_package  # noqa: F401  # isort: skip
from .core import *

from .filter_funcs import (
    filtergraph_animated_thumb,
    filtergraph_blurred_padding,
)

from .ffmpeg_funcs import (
    run_ffmpeg_subprocess,
    compress,
    splice,
    crop,
    make_thumb,
    make_animated_thumb,
    compress_video_by_bitrate,
    #make_animated_thumb_old,
)
from .ffmpeg_compilations import (
    create_montage,
    create_compilation,
)
from .ffmpeg_join import (
    JoinClip,
    JoinMismatchError,
    JoinPlan,
    encode_segment,
    join_segments,
    plan_join,
    probe_join_clip,
    segment_frames,
    verify_join,
)
