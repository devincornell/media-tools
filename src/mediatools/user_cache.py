from __future__ import annotations

import os
from pathlib import Path


def user_cache_dir() -> Path:
    '''Where data that can be recomputed is kept by default: `$XDG_CACHE_HOME/mediatools`, or `~/.cache/mediatools`.'''
    return Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() / "mediatools"
