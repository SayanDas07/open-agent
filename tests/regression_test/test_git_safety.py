"""Git rules that must never break: no reset, no push, no checkout, no forced merge."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.workspace.git import GitError, check_allowed, git
from src.workspace.manager import Workspace
from tests.conftest import git as run_git


@pytest.mark.parametrize(
    "args",
    [
        ("reset", "--hard", "HEAD"),
        ("push", "origin", "main"),
        ("checkout", "main"),
        ("switch", "main"),
        ("-c", "x=y", "push"),
    ],
)
def test_forbidden_commands_are_refused(args: tuple[str, ...]) -> None:
    with pytest.raises(GitError, match="never runs"):
        check_allowed(args)


async def test_forbidden_command_never_reaches_git(repo: Path) -> None:
    with pytest.raises(GitError):
        await git("reset", "--hard", "HEAD", cwd=repo)


async def test_lane_conflict_is_aborted(workspace: Workspace, repo: Path, tmp_path: Path) -> None:
    base = run_git(repo, "rev-parse", "HEAD")
    a, b = tmp_path / "a", tmp_path / "b"
    await workspace.create_worktree(repo, "x/a", a, base)
    await workspace.create_worktree(repo, "x/b", b, base)
    (a / "README.md").write_text("from a\n")
    (b / "README.md").write_text("from b\n")
    await workspace.commit_all(a, "a")
    await workspace.commit_all(b, "b")
    result = await workspace.merge_branch(a, "x/b", "join")
    assert not result.ok and "CONFLICT" in result.detail
    assert run_git(a, "status", "--porcelain") == ""  # the failed merge was aborted


async def test_merge_into_refuses_other_branch_or_dirty_tree(
    workspace: Workspace, repo: Path, tmp_path: Path
) -> None:
    base = run_git(repo, "rev-parse", "HEAD")
    await workspace.create_worktree(repo, "openagent/r2", tmp_path / "t", base)
    wrong = await workspace.merge_into(repo, "openagent/r2", "develop", "m")
    assert not wrong.ok and "started from 'develop'" in wrong.detail
    (repo / "README.md").write_text("local edit\n")
    dirty = await workspace.merge_into(repo, "openagent/r2", "main", "m")
    assert not dirty.ok and "uncommitted" in dirty.detail
    assert (repo / "README.md").read_text() == "local edit\n"  # never touched
