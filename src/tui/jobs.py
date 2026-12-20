"""Background work in the chat: shell commands and workflow runs."""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from src.adapters.process import terminate_tree

JobKind = Literal["shell", "workflow"]
JobState = Literal["running", "done", "failed", "stopped"]
Listener = Callable[["Job", str], None]

_READ_CHUNK = 64 * 1024


@dataclass(slots=True)
class Job:
    """One piece of background (or foreground) work.

    Attributes
    ----------
    background
        False while its output is shown live; Ctrl+B sets it.
    tail
        The last lines of output, kept for ``/jobs N``.
    """

    id: int
    kind: JobKind
    title: str
    background: bool
    tail: deque[str]
    state: JobState = "running"
    exit_code: int | None = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None


class Jobs:
    """Starts, tracks and stops jobs; reports output lines and endings to a listener."""

    def __init__(self, keep_lines: int, kill_grace: float, listener: Listener) -> None:
        self._keep = keep_lines
        self._grace = kill_grace
        self._listener = listener
        self._next = 0
        self.all: dict[int, Job] = {}

    def _new(self, kind: JobKind, title: str, background: bool) -> Job:
        self._next += 1
        job = Job(self._next, kind, title, background, deque(maxlen=self._keep))
        self.all[job.id] = job
        return job

    def emit(self, job: Job, line: str) -> None:
        """Record a line of output and pass it on."""
        job.tail.append(line)
        self._listener(job, line)

    def running(self) -> list[Job]:
        """Jobs still running."""
        return [job for job in self.all.values() if job.state == "running"]

    def foreground(self) -> Job | None:
        """Return the running job whose output is shown live, if any."""
        return next((j for j in self.running() if not j.background), None)

    def start_shell(
        self,
        shell: tuple[str, ...],
        command: str,
        *,
        cwd: Path,
        env: Mapping[str, str],
        background: bool,
    ) -> Job:
        """Run ``shell + [command]`` in its own process group."""
        job = self._new("shell", command, background)
        job.task = asyncio.create_task(self._shell(job, shell, command, cwd, env))
        return job

    async def _shell(
        self, job: Job, shell: tuple[str, ...], command: str, cwd: Path, env: Mapping[str, str]
    ) -> None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *shell,
                command,
                cwd=cwd,
                env=dict(env),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as error:
            job.state = "failed"
            self.emit(job, f"cannot start: {error}")
            self._listener(job, "")
            return
        reader = asyncio.create_task(self._read(job, proc))
        stopper = asyncio.create_task(job.stop.wait())
        done, _ = await asyncio.wait({reader, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if stopper in done and proc.returncode is None:
            await terminate_tree(proc, self._grace)
            job.state = "stopped"
        stopper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stopper
        await reader
        job.exit_code = await proc.wait()
        if job.state == "running":
            job.state = "done" if job.exit_code == 0 else "failed"
        self._listener(job, "")

    async def _read(self, job: Job, proc: asyncio.subprocess.Process) -> None:
        buffer = b""
        while proc.stdout is not None and (chunk := await proc.stdout.read(_READ_CHUNK)):
            buffer += chunk
            *lines, buffer = buffer.split(b"\n")
            for line in lines:
                self.emit(job, line.decode(errors="replace"))
        if buffer:
            self.emit(job, buffer.decode(errors="replace"))

    def start_workflow(self, title: str, work: Callable[[Job], Awaitable[str]]) -> Job:
        """Run a workflow coroutine as a background job; it reports lines via :meth:`emit`."""
        job = self._new("workflow", title, True)

        async def run() -> None:
            try:
                status = await work(job)
            except Exception as error:  # reported to the person, never raised into the UI
                job.state = "failed"
                self.emit(job, f"error: {error}")
            else:
                job.state = "done" if status == "succeeded" else "failed"
                if status == "cancelled":
                    job.state = "stopped"
            self._listener(job, "")

        job.task = asyncio.create_task(run())
        return job

    def stop(self, job_id: int) -> bool:
        """Ask a running job to stop; False when there is no such running job."""
        job = self.all.get(job_id)
        if job is None or job.state != "running":
            return False
        job.stop.set()
        return True

    async def close(self) -> None:
        """Stop everything still running (when the chat quits)."""
        for job in self.running():
            job.stop.set()
        tasks = [j.task for j in self.all.values() if j.task is not None]
        await asyncio.gather(*tasks, return_exceptions=True)
