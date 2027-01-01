from __future__ import annotations

import asyncio
import collections
from collections.abc import Awaitable, Callable, Sequence

LOGGED_LINES = 400


async def run_ffmpeg(
    argv: Sequence[str],
    on_progress: Callable[[float, str], Awaitable[None]],
    log: Callable[[str], None],
) -> tuple[int, list[str]]:
    '''Run an ffmpeg command that has `-progress pipe:1`. The process is killed if this is canceled.

    `on_progress` gets the seconds written so far and the speed (such as `2.1x`, or empty). Returns the exit code and the
    last lines ffmpeg wrote to stderr.
    '''
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    tail: collections.deque[str] = collections.deque(maxlen=40)

    async def read_stderr() -> None:
        assert proc.stderr is not None
        logged = 0
        async for raw in proc.stderr:
            line = raw.decode(errors="replace").rstrip()
            if not line:
                continue
            tail.append(line)
            if logged < LOGGED_LINES:
                log(line)
            elif logged == LOGGED_LINES:
                log("... (further ffmpeg output omitted)")
            logged += 1

    stderr_task = asyncio.create_task(read_stderr())
    try:
        assert proc.stdout is not None
        stats: dict[str, str] = {}
        async for raw in proc.stdout:
            key, _, value = raw.decode(errors="replace").strip().partition("=")
            stats[key] = value
            if key != "progress":
                continue
            try:
                done = int(stats.get("out_time_us", "0")) / 1_000_000
            except ValueError:  # "N/A" until something was written
                done = 0.0
            speed = stats.get("speed", "").strip()
            await on_progress(done, "" if speed == "N/A" else speed)
        code = await proc.wait()
        await stderr_task
        return code, list(tail)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        stderr_task.cancel()


def failure_reason(code: int, tail: Sequence[str]) -> str:
    '''The most telling line of what a failed command wrote.'''
    return next((line for line in reversed(tail) if line and not line.startswith(" ")), f"exit code {code}")
