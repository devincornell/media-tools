from __future__ import annotations

import asyncio
from unittest import mock

import pytest

from mediatools.application.media_jobs import accelerator as module
from mediatools.application.media_jobs.accelerator import Accelerator


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    log: list[str] = []
    monkeypatch.setattr(module, "release_model_device_memory", lambda model: log.append(f"unload {model}"))
    return log


async def _no_wait() -> None:
    pass


def test_model_is_kept_between_turns_and_unloaded_before_anything_else_loads(events: list[str]):
    async def load(name: str) -> str:
        events.append(f"load {name}")
        return name

    async def run() -> None:
        gpu = Accelerator()
        async with gpu.model_user():
            async with gpu.model_user():
                for name in ("a", "a", "b"):
                    async with gpu.model(name, load, on_wait=_no_wait) as model:
                        assert model == name
            assert events == ["load a", "unload a", "load b"]
            async with gpu.exclusive(on_wait=_no_wait):
                assert events[-1] == "unload b"
            async with gpu.model("b", load, on_wait=_no_wait):
                pass
        assert events[3:] == ["unload b", "load b", "unload b"]

    asyncio.run(run())


def test_failed_load_is_retried_by_the_next_turn(events: list[str]):
    async def run() -> None:
        gpu = Accelerator()
        load = mock.AsyncMock(side_effect=[RuntimeError("out of memory"), "a"])
        async with gpu.model_user():
            with pytest.raises(RuntimeError):
                async with gpu.model("a", load, on_wait=_no_wait):
                    pass
            async with gpu.model("a", load, on_wait=_no_wait) as model:
                assert model == "a"

    asyncio.run(run())


def test_canceled_waiter_leaves_the_line(events: list[str]):
    class Canceled(Exception):
        pass

    async def run() -> None:
        gpu = Accelerator()
        order: list[str] = []
        waits = 0

        async def cancel_on_second_wait() -> None:
            nonlocal waits
            waits += 1
            if waits == 2:
                raise Canceled

        async def turn(name: str, on_wait: module.OnWait) -> None:
            async with gpu.exclusive(on_wait=on_wait, poll=0.02):
                order.append(name)

        async with gpu.exclusive(on_wait=_no_wait):
            canceled = asyncio.create_task(turn("canceled", cancel_on_second_wait))
            await asyncio.sleep(0)
            others = [asyncio.create_task(turn(name, _no_wait)) for name in ("first", "second")]
            with pytest.raises(Canceled):
                await canceled
            assert order == []
        await asyncio.wait_for(asyncio.gather(*others), 2)
        assert order == ["first", "second"]

    asyncio.run(run())
