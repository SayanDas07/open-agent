"""Worktree operations, against real git in temporary repositories."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.workspace.git import GitError
from src.workspace.manager import Workspace
from tests.conftest import git as run_git


async def test_inspect(workspace: Workspace, repo: Path, tmp_path: Path) -> None:
    state = await workspace.inspect(repo / ".")
    assert state.root == repo and state.branch == "main" and not state.dirty
    (repo / "new.txt").write_text("x")
    assert (await workspace.inspect(repo)).dirty
    with pytest.raises(GitError, match="not inside a git repository"):
        await workspace.inspect(tmp_path)


async def test_worktree_commit_merge_and_cleanup(
    workspace: Workspace, repo: Path, tmp_path: Path
) -> None:
    base = run_git(repo, "rev-parse", "HEAD")
    tree = tmp_path / "wt"
    await workspace.create_worktree(repo, "openagent/r1", tree, base)
    assert run_git(repo, "branch", "--show-current") == "main"  # the user's folder is untouched

    assert await workspace.commit_all(tree, "nothing") is None
    (tree / "feature.txt").write_text("feature\n")
    sha = await workspace.commit_all(tree, "add feature")
    assert sha is not None and run_git(tree, "log", "-1", "--format=%s") == "add feature"
    assert not (repo / "feature.txt").exists()

    lane = tmp_path / "lane"
    await workspace.create_worktree(repo, "openagent/r1--b", lane, sha)
    (lane / "other.txt").write_text("other\n")
    await workspace.commit_all(lane, "lane work")
    merged = await workspace.merge_branch(tree, "openagent/r1--b", "join")
    assert merged.ok and (tree / "other.txt").exists()

    result = await workspace.merge_into(repo, "openagent/r1", "main", "merge run")
    assert result.ok and (repo / "feature.txt").exists()

    await workspace.remove_worktree(repo, lane)
    await workspace.remove_worktree(repo, tree)
    await workspace.delete_branch(repo, "openagent/r1--b")
    await workspace.delete_branch(repo, "openagent/r1")
    assert run_git(repo, "branch", "--list", "openagent/*") == ""


async def test_commit_identity_falls_back_only_when_git_has_none(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    bare = tmp_path / "bare"
    bare.mkdir()
    run_git(bare, "init", "-q", "-b", "main")
    (bare / "f").write_text("x")
    assert await workspace.commit_all(bare, "first")
    assert run_git(bare, "log", "-1", "--format=%an <%ae>") == "openagent <openagent@localhost>"
