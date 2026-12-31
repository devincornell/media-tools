from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from ...jobs.resources import release_model_device_memory

OnWait = Callable[[], Awaitable[None]]


class Accelerator:
    '''Turns on the GPU for the jobs running in one worker process, so that their models never have to fit side by side.

    Turns are first come, first served. The last model stays loaded between turns while a job in `model_user` may
    need it again, so jobs using the same model share one copy.
    '''

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._users = 0
        self._model: Any = None
        self._model_name: str | None = None

    @contextlib.asynccontextmanager
    async def exclusive(self, *, on_wait: OnWait, poll: float = 5.0) -> AsyncIterator[None]:
        '''A turn for work that manages its own memory; the shared model is unloaded first.'''
        async with self._turn(on_wait, poll):
            self._unload()
            yield

    @contextlib.asynccontextmanager
    async def model(
        self, name: str, load: Callable[[str], Awaitable[Any]], *, on_wait: OnWait, poll: float = 5.0
    ) -> AsyncIterator[Any]:
        '''A turn with the model `name`, loaded with `load` unless it still is. Only use it within `model_user`.'''
        async with self._turn(on_wait, poll):
            if self._model_name != name:
                self._unload()
                self._model = await load(name)
                self._model_name = name
            yield self._model

    @contextlib.asynccontextmanager
    async def model_user(self) -> AsyncIterator[None]:
        '''Keep the shared model loaded between turns; it is unloaded when the last user leaves.'''
        self._users += 1
        try:
            yield
        finally:
            self._users -= 1
            if self._users == 0:
                self._unload()

    @contextlib.asynccontextmanager
    async def _turn(self, on_wait: OnWait, poll: float) -> AsyncIterator[None]:
        '''Hold the lock; while waiting, `on_wait` is awaited every `poll` seconds without losing the place in line.'''
        acquiring = asyncio.create_task(self._lock.acquire())
        try:
            await asyncio.sleep(0)
            while not acquiring.done():
                await on_wait()
                await asyncio.wait({acquiring}, timeout=poll)
            yield
        finally:
            if not acquiring.cancel():
                self._lock.release()

    def _unload(self) -> None:
        if self._model_name is None:
            return
        model, self._model, self._model_name = self._model, None, None
        release_model_device_memory(model)
