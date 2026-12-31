from __future__ import annotations

import contextlib
import contextvars
import gc
import logging
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from typing import Any

logger = logging.getLogger(__name__)


class JobResources:
    """Track process groups and other external resources owned by one job attempt."""

    def __init__(self) -> None:
        self._processes: set[subprocess.Popen[Any]] = set()
        self._lock = threading.Lock()
        self._terminated = False

    def register_process(self, process: subprocess.Popen[Any]) -> None:
        with self._lock:
            terminated = self._terminated
            if not terminated:
                self._processes.add(process)
        if terminated:
            terminate_process(process)

    def unregister_process(self, process: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._processes.discard(process)

    def terminate_processes(self) -> None:
        with self._lock:
            self._terminated = True
            processes = list(self._processes)
        for process in processes:
            terminate_process(process)

    def clear(self) -> None:
        with self._lock:
            self._processes.clear()


_ACTIVE_RESOURCES: contextvars.ContextVar[JobResources | None] = contextvars.ContextVar(
    "mediatools_job_resources", default=None
)


@contextlib.contextmanager
def active_job_resources(resources: JobResources) -> Iterator[None]:
    token = _ACTIVE_RESOURCES.set(resources)
    try:
        yield
    finally:
        _ACTIVE_RESOURCES.reset(token)


def register_process(process: subprocess.Popen[Any]) -> None:
    resources = _ACTIVE_RESOURCES.get()
    if resources is not None:
        resources.register_process(process)


def unregister_process(process: subprocess.Popen[Any]) -> None:
    resources = _ACTIVE_RESOURCES.get()
    if resources is not None:
        resources.unregister_process(process)


def terminate_process(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=2)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except ProcessLookupError:
        return
    process.wait()


def release_accelerator_memory() -> None:
    """Release Torch's unused accelerator allocations without importing optional dependencies."""
    gc.collect()
    torch = sys.modules.get("torch")
    if torch is None:
        return
    cuda = getattr(torch, "cuda", None)
    if cuda is not None and cuda.is_available():
        try:
            cuda.empty_cache()
        except RuntimeError:
            logger.warning("Failed to clear CUDA's allocator cache", exc_info=True)
        with contextlib.suppress(RuntimeError):
            cuda.ipc_collect()
    backends = getattr(torch, "backends", None)
    mps = getattr(backends, "mps", None)
    if mps is not None and mps.is_available():
        try:
            torch.mps.empty_cache()
        except RuntimeError:
            logger.warning("Failed to clear Metal's allocator cache", exc_info=True)


def release_model_device_memory(model: Any) -> None:
    """Move a Torch-style model off the accelerator before dropping job references."""
    if model is None:
        return
    move = getattr(model, "to", None)
    if move is not None:
        try:
            move("cpu")
        except Exception:
            logger.warning("Failed to move model off its accelerator", exc_info=True)
    release_accelerator_memory()
