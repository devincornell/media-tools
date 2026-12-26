from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from .errors import PathOutsideRootError


def resolve_allowed_source(source: str, allowed_roots: Iterable[Path]) -> Path:
    '''Require `source` to be inside one of `allowed_roots`, lexically, so symlinks inside a root are followed.

    The allow-list is therefore only as strict as the symlinks you create inside the roots.
    '''
    if not os.path.isabs(source):
        raise PathOutsideRootError(f"Source must be an absolute path: {source}")
    path = Path(os.path.normpath(source))
    if not any(path.is_relative_to(os.path.normpath(root)) for root in allowed_roots):
        raise PathOutsideRootError(f"Source is not inside an allowed folder: {source}")
    return path


def is_unrestricted(allowed_roots: Iterable[Path]) -> bool:
    '''Whether `allowed_roots` covers the whole file system.'''
    return Path("/") in allowed_roots


def resolve_flow_cache_dir(cache_dir: str, default: Path, allowed_roots: Iterable[Path]) -> Path:
    '''Require an optical flow cache folder to be absolute and inside `default` or one of `allowed_roots`.'''
    try:
        return resolve_allowed_source(cache_dir, (default, *allowed_roots))
    except PathOutsideRootError as e:
        raise PathOutsideRootError(
            "Cache directory must be an absolute path inside the default flow cache folder, "
            f"a library or a copy source root: {cache_dir}"
        ) from e
