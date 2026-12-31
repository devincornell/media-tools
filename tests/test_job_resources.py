from __future__ import annotations

import asyncio
import gc
import os
import signal
import subprocess
import sys
import threading
import weakref
from types import SimpleNamespace
from unittest import mock

import pytest

from mediatools.jobs.resources import (
    JobResources,
    release_accelerator_memory,
    release_model_device_memory,
)
from mediatools.jobs.worker import JobContext, JobWorker
from mediatools.video.ffmpeg.core.command import run_ffmpeg_subprocess


def test_job_resources_terminate_process_group(monkeypatch):
    process = mock.Mock(spec=subprocess.Popen)
    process.pid = 1234
    process.poll.return_value = None
    process.wait.return_value = 0
    killpg = mock.Mock()
    monkeypatch.setattr(os, "killpg", killpg)

    resources = JobResources()
    resources.register_process(process)
    resources.terminate_processes()

    killpg.assert_called_once_with(process.pid, signal.SIGTERM)
    process.wait.assert_called_once_with(timeout=2)


def test_process_started_after_cancellation_is_terminated(monkeypatch):
    second = mock.Mock(spec=subprocess.Popen)
    second.pid = 5678
    second.poll.return_value = None
    second.wait.return_value = 0
    killpg = mock.Mock()
    monkeypatch.setattr(os, "killpg", killpg)
    resources = JobResources()

    resources.terminate_processes()
    resources.register_process(second)

    killpg.assert_called_once_with(second.pid, signal.SIGTERM)
    assert not resources._processes


def test_cancelled_thread_call_waits_for_blocking_work(monkeypatch):
    async def run() -> None:
        started = threading.Event()
        finished = threading.Event()
        terminate = mock.Mock(side_effect=started.set)
        ctx = JobContext(SimpleNamespace(id="job"), mock.Mock())  # type: ignore[arg-type]
        monkeypatch.setattr(ctx.resources, "terminate_processes", terminate)

        def work() -> None:
            started.set()
            while not terminate.called:
                threading.Event().wait(0.01)
            finished.set()

        task = asyncio.create_task(ctx.run_in_thread(work))
        assert await asyncio.to_thread(started.wait, 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        terminate.assert_called_once_with()
        assert finished.is_set()

    asyncio.run(run())


def test_cancellation_terminates_tracked_subprocess_group():
    async def run() -> None:
        ctx = JobContext(SimpleNamespace(id="job"), mock.Mock())  # type: ignore[arg-type]
        task = asyncio.create_task(
            ctx.run_in_thread(
                run_ffmpeg_subprocess,
                [sys.executable, "-c", "import time; time.sleep(60)"],
            )
        )
        for _ in range(100):
            if ctx.resources._processes:
                break
            await asyncio.sleep(0.01)
        assert ctx.resources._processes

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        assert not ctx.resources._processes

    asyncio.run(run())


def test_releases_torch_caches_without_importing_torch(monkeypatch):
    cuda = mock.Mock()
    cuda.is_available.return_value = True
    mps = mock.Mock()
    mps.is_available.return_value = True
    torch = SimpleNamespace(
        cuda=cuda,
        backends=SimpleNamespace(mps=mps),
        mps=mock.Mock(),
    )
    monkeypatch.setitem(__import__("sys").modules, "torch", torch)

    release_accelerator_memory()

    cuda.empty_cache.assert_called_once_with()
    cuda.ipc_collect.assert_called_once_with()
    torch.mps.empty_cache.assert_called_once_with()


def test_model_is_moved_off_device_before_cache_release(monkeypatch):
    calls = mock.Mock()
    model = calls.model
    release = calls.release
    monkeypatch.setattr("mediatools.jobs.resources.release_accelerator_memory", release)

    release_model_device_memory(model)

    model.to.assert_called_once_with("cpu")
    release.assert_called_once_with()
    assert calls.mock_calls[:2] == [mock.call.model.to("cpu"), mock.call.release()]


def test_failed_job_drops_its_model_before_releasing_memory(monkeypatch):
    class Model:
        pass

    models: list[weakref.ref[Model]] = []
    alive: list[bool] = []

    class Handler:
        async def execute(self, job_id, ctx):
            def load():
                model = Model()
                models.append(weakref.ref(model))
                raise RuntimeError("out of memory")

            await ctx.run_in_thread(load)

    def release() -> None:
        gc.collect()
        alive.append(models[0]() is not None)

    monkeypatch.setattr("mediatools.jobs.worker.release_accelerator_memory", release)
    # pytest keeps logged tracebacks, which would keep the model alive too.
    monkeypatch.setattr("mediatools.jobs.worker.logger", mock.Mock())
    job = SimpleNamespace(id="job", job_type="x", attempt_count=1, max_attempts=1, cancel_requested_at=None)
    worker = JobWorker(repo=mock.AsyncMock(), handlers={"x": Handler()})

    asyncio.run(worker._execute(job))  # type: ignore[arg-type]

    assert alive == [False]
