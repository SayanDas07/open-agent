"""Process mechanics for agent servers: clean environments and whole-tree termination."""

from __future__ import annotations

import asyncio
import contextlib
import signal
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

import psutil

_READ_CHUNK = 64 * 1024
_STDERR_TAIL_CHARS = 4096


def worker_env(
    env: Mapping[str, str], drop: Iterable[str] = (), add: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Copy ``env`` without the ``drop`` variables, then apply ``add``.

    Profiles list the variables that tie a process to a parent session of the
    same agent; those must not leak into worker agents.
    """
    dropped = set(drop)
    result = {name: value for name, value in env.items() if name not in dropped}
    result.update(add or {})
    return result


@dataclass(frozen=True, slots=True)
class ProcessExit:
    """How an agent process ended.

    Attributes
    ----------
    exit_code
        The exit status, or ``None`` if the process never started or was
        killed by a signal.
    signal_name
        The signal that killed the process, if any.
    cancelled
        True when openagent terminated the process on purpose.
    spawn_error
        Set when the process could not be started at all.
    stderr_tail
        The last few KB of stderr, for error messages.
    """

    exit_code: int | None
    signal_name: str | None
    cancelled: bool
    spawn_error: str | None
    stderr_tail: str


def _signal_all(procs: list[psutil.Process], sig: signal.Signals) -> None:
    for proc in procs:
        with contextlib.suppress(psutil.NoSuchProcess):
            proc.send_signal(sig)


async def terminate_tree(proc: asyncio.subprocess.Process, grace_seconds: float) -> None:
    """Terminate a child process and all its descendants.

    Sends SIGTERM to the whole tree, waits up to ``grace_seconds``, then sends
    SIGKILL to anything still alive. Agents spawn their own children (shells,
    MCP servers, test runners), which would otherwise be orphaned.

    The direct child is waited on through asyncio only. Reaping it with psutil
    would steal its exit status from asyncio. The descendants are not our
    children, so psutil merely polls them.
    """
    if proc.returncode is not None:
        return
    try:
        descendants = psutil.Process(proc.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        descendants = []
    _signal_all(descendants, signal.SIGTERM)
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        async with asyncio.timeout(grace_seconds):
            await proc.wait()
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
    _, alive = await asyncio.to_thread(psutil.wait_procs, descendants, timeout=grace_seconds)
    _signal_all(alive, signal.SIGKILL)
