"""Run a shell node's command in a worktree, in its own process group."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from src.adapters.process import terminate_tree


@dataclass(frozen=True, slots=True)
class ShellResult:
    """How a command ended.

    Attributes
    ----------
    exit_code
        ``None`` when it did not start, was stopped, or timed out.
    stdout, stderr
        The bounded tail of each stream. Full bytes are in the artifacts.
    """

    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool = False
    cancelled: bool = False
    spawn_error: str | None = None


def _tail(path: Path, cap: int) -> str:
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - cap))
        return stream.read(cap).decode(errors="replace")


async def run_shell(
    shell: tuple[str, ...],
    command: str,
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
    stop: asyncio.Event,
    kill_grace: float,
    artifacts: Path,
    capture_bytes: int,
) -> ShellResult:
    """Run ``shell + [command]``; stop it (whole tree) on timeout or when ``stop`` is set."""
    if stop.is_set():
        return ShellResult(None, "", "", cancelled=True)
    artifacts.mkdir(parents=True, mode=0o700, exist_ok=True)
    out, err = artifacts / "stdout.txt", artifacts / "stderr.txt"
    try:
        with contextlib.ExitStack() as stack:
            streams = [
                stack.enter_context(
                    os.fdopen(
                        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600),
                        "wb",
                    )
                )
                for path in (out, err)
            ]
            proc = await asyncio.create_subprocess_exec(
                *shell,
                command,
                cwd=cwd,
                env=dict(env),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=streams[0],
                stderr=streams[1],
                start_new_session=True,
            )
    except OSError as error:
        return ShellResult(None, "", "", spawn_error=str(error))
    waiter = asyncio.create_task(proc.wait())
    stopper = asyncio.create_task(stop.wait())
    timed_out = cancelled = False
    try:
        done, _ = await asyncio.wait(
            {waiter, stopper}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        if waiter not in done:
            cancelled = stopper in done
            timed_out = not cancelled
            await terminate_tree(proc, kill_grace)
    finally:
        stopper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stopper
        await waiter
    stopped = timed_out or cancelled
    return ShellResult(
        exit_code=None if stopped else proc.returncode,
        stdout=_tail(out, capture_bytes),
        stderr=_tail(err, capture_bytes),
        timed_out=timed_out,
        cancelled=cancelled,
    )
