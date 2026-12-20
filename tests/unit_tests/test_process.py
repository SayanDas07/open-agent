"""Process mechanics: whole-tree termination and clean environments."""

from __future__ import annotations

import asyncio
from pathlib import Path

import psutil

from src.adapters.process import terminate_tree, worker_env


async def test_terminate_keeps_the_real_exit_status_and_kills_grandchildren(
    tmp_path: Path,
) -> None:
    pid_file = tmp_path / "grandchild.pid"
    proc = await asyncio.create_subprocess_exec(
        "/bin/sh",
        "-c",
        f"sleep 60 & echo $! > {pid_file}; wait",
        stdout=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    while not pid_file.exists() or not pid_file.read_text().strip():  # noqa: ASYNC110
        await asyncio.sleep(0.02)
    grandchild = int(pid_file.read_text())
    await terminate_tree(proc, grace_seconds=2.0)
    # psutil must not have reaped the child behind asyncio's back (which
    # would turn this into a bogus returncode 255).
    assert proc.returncode == -15
    assert (
        not psutil.pid_exists(grandchild)
        or psutil.Process(grandchild).status() == psutil.STATUS_ZOMBIE
    )


async def test_terminate_of_a_finished_process_is_a_no_op() -> None:
    proc = await asyncio.create_subprocess_exec("/bin/true")
    await proc.wait()
    await terminate_tree(proc, grace_seconds=1.0)
    assert proc.returncode == 0


def test_worker_env_drops_listed_variables_and_adds_extras() -> None:
    env = worker_env(
        {"PATH": "/bin", "PARENT_SESSION": "1", "PARENT_TOKEN": "t"},
        drop=("PARENT_SESSION", "PARENT_TOKEN"),
        add={"EXTRA": "x"},
    )
    assert env == {"PATH": "/bin", "EXTRA": "x"}


def test_worker_env_keeps_everything_without_a_drop_list() -> None:
    assert worker_env({"PARENT_SESSION": "1"}) == {"PARENT_SESSION": "1"}
