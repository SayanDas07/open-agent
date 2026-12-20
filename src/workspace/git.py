"""The only way openagent runs git.

Rules enforced here, for every call:

- ``cwd`` is always passed explicitly.
- ``reset --hard``, ``push``, ``checkout`` and ``switch`` are refused outright.
  Going back means a new branch from a node's commit, or ``git revert``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

FORBIDDEN_COMMANDS = frozenset({"push", "checkout", "switch"})


class GitError(Exception):
    """A git command failed."""


@dataclass(frozen=True, slots=True)
class GitResult:
    """Outcome of one git command."""

    code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        """Whether git exited with status 0."""
        return self.code == 0


def check_allowed(args: tuple[str, ...]) -> None:
    """Refuse commands openagent must never run.

    Raises
    ------
    GitError
        For ``reset --hard``, ``push``, ``checkout`` or ``switch``.
    """
    words = [a for a in args if not a.startswith("-") and "=" not in a]
    command = words[0] if words else ""
    if command in FORBIDDEN_COMMANDS:
        raise GitError(f"openagent never runs `git {command}`")
    if command == "reset" and "--hard" in args:
        raise GitError("openagent never runs `git reset --hard`")


async def git(*args: str, cwd: Path, check: bool = True) -> GitResult:
    """Run ``git <args>`` in ``cwd``.

    Raises
    ------
    GitError
        If the command is forbidden, or fails while ``check`` is true.
    """
    check_allowed(args)
    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as error:
        raise GitError(f"cannot run git: {error}") from error
    out, err = await proc.communicate()
    result = GitResult(
        proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")
    )
    if check and not result.ok:
        detail = (result.stderr or result.stdout).strip()
        raise GitError(f"git {' '.join(args)} failed: {detail}")
    return result
