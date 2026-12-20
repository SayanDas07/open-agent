"""Parts of the chat on their own: modes, command parsing, jobs."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from src.adapters.base import (
    PermissionLevel,
)
from src.tui.commands import parse_command, split_pairs
from src.tui.jobs import Job, Jobs
from src.tui.modes import Mode


def test_modes_map_to_permission_levels_and_cycle() -> None:
    assert [m.level for m in Mode] == [
        PermissionLevel.READ,
        PermissionLevel.EDIT,
        PermissionLevel.FULL,
    ]
    assert Mode.PLAN.next() is Mode.MANUAL
    assert Mode.AUTO.next() is Mode.PLAN


def test_parse_commands() -> None:
    command = parse_command('/run fix-tests "the parser" agent=alpha')
    assert command is not None
    assert (command.name, command.args) == ("run", ("fix-tests", "the parser", "agent=alpha"))
    assert parse_command("hello /there") is None
    assert parse_command("//not a command") is None
    assert split_pairs(("a", "b", "k=v", "x=1=2")) == (["a", "b"], {"k": "v", "x": "1=2"})
    with pytest.raises(ValueError, match="quotation"):
        parse_command('/run "unbalanced')


async def test_shell_job_output_and_stop(tmp_path: Path) -> None:
    seen: list[tuple[int, str]] = []
    jobs = Jobs(100, 1.0, lambda job, line: seen.append((job.id, line)))
    job = jobs.start_shell(
        ("/bin/sh", "-c"),
        "echo one; echo two",
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        background=False,
    )
    assert job.task is not None
    await job.task
    assert job.state == "done" and job.exit_code == 0
    assert list(job.tail) == ["one", "two"]
    assert (job.id, "") in seen  # the ending is reported

    slow = jobs.start_shell(
        ("/bin/sh", "-c"), "sleep 30", cwd=tmp_path, env={"PATH": "/usr/bin:/bin"}, background=True
    )
    assert jobs.foreground() is None
    assert jobs.stop(slow.id)
    assert slow.task is not None
    await asyncio.wait_for(slow.task, 10)
    assert slow.state == "stopped"
    assert not jobs.stop(slow.id)


async def test_workflow_job_reports_its_status(tmp_path: Path) -> None:
    jobs = Jobs(100, 1.0, lambda _job, _line: None)

    async def work(job: Job) -> str:
        jobs.emit(job, "working")
        return "succeeded"

    job = jobs.start_workflow("wf", work)
    assert job.task is not None
    await job.task
    assert job.state == "done" and list(job.tail) == ["working"]
