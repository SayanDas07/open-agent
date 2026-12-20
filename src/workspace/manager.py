"""Run worktrees, parallel lanes, node commits, merge and discard.

The user's own folder is only ever read, except by ``merge_into`` (which the
user runs explicitly with ``openagent merge``). Agents work in worktrees under
the run folder, each on its own branch.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from filelock import AsyncFileLock

from src.workspace.git import GitError, git


@dataclass(frozen=True, slots=True)
class RepoState:
    """What the user's repository looks like at the start of a run."""

    root: Path
    branch: str | None
    head: str
    dirty: bool


@dataclass(frozen=True, slots=True)
class MergeResult:
    """Outcome of merging one branch into another."""

    ok: bool
    detail: str = ""


class Workspace:
    """Git operations for runs, serialized per repository with a file lock.

    Parameters
    ----------
    locks_dir
        Folder for the per-repository lock files.
    lock_timeout
        Seconds to wait for another run's git operation on the same repository.
    commit_name, commit_email
        Identity for node commits, used only when git has none configured.
    """

    def __init__(
        self, locks_dir: Path, lock_timeout: float, commit_name: str, commit_email: str
    ) -> None:
        self._locks_dir = locks_dir
        self._lock_timeout = lock_timeout
        self._commit_name = commit_name
        self._commit_email = commit_email

    def _lock(self, repo: Path) -> AsyncFileLock:
        self._locks_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        digest = hashlib.sha256(str(repo).encode()).hexdigest()[:16]
        return AsyncFileLock(str(self._locks_dir / f"{digest}.lock"), timeout=self._lock_timeout)

    @staticmethod
    async def inspect(path: Path) -> RepoState:
        """Describe the repository containing ``path`` (read-only).

        Raises
        ------
        GitError
            If ``path`` is not inside a git repository with at least one commit.
        """
        top = await git("rev-parse", "--show-toplevel", cwd=path, check=False)
        if not top.ok:
            raise GitError(f"{path} is not inside a git repository")
        root = Path(top.stdout.strip())
        head = await git("rev-parse", "--verify", "HEAD", cwd=root, check=False)
        if not head.ok:
            raise GitError(f"{root} has no commits yet")
        branch = await git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=root, check=False)
        status = await git("status", "--porcelain", cwd=root)
        return RepoState(
            root=root,
            branch=branch.stdout.strip() if branch.ok else None,
            head=head.stdout.strip(),
            dirty=bool(status.stdout.strip()),
        )

    async def create_worktree(self, repo: Path, branch: str, path: Path, start: str) -> None:
        """Create ``branch`` at ``start`` and check it out in a new worktree at ``path``."""
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        async with self._lock(repo):
            await git("worktree", "add", "-b", branch, str(path), start, cwd=repo)

    @staticmethod
    async def head(path: Path) -> str:
        """Return the commit checked out in a worktree."""
        return (await git("rev-parse", "HEAD", cwd=path)).stdout.strip()

    async def commit_all(self, path: Path, message: str) -> str | None:
        """Commit every change in a worktree; return the commit, or ``None`` if nothing changed."""
        await git("add", "--all", cwd=path)
        if (await git("diff", "--cached", "--quiet", cwd=path, check=False)).ok:
            return None
        identity: list[str] = []
        if not (await git("config", "user.email", cwd=path, check=False)).stdout.strip():
            identity = [
                "-c",
                f"user.name={self._commit_name}",
                "-c",
                f"user.email={self._commit_email}",
            ]
        await git(*identity, "commit", "--quiet", "--no-verify", "-m", message, cwd=path)
        return await self.head(path)

    @staticmethod
    async def merge_branch(path: Path, branch: str, message: str) -> MergeResult:
        """Merge ``branch`` into the worktree at ``path``; on conflict, abort that merge."""
        result = await git(
            "merge", "--no-ff", "--no-edit", "-m", message, branch, cwd=path, check=False
        )
        if result.ok:
            return MergeResult(True)
        await git("merge", "--abort", cwd=path, check=False)
        return MergeResult(False, (result.stdout + result.stderr).strip())

    async def remove_worktree(self, repo: Path, path: Path) -> None:
        """Remove a worktree folder; its branch is kept."""
        async with self._lock(repo):
            if path.exists():
                await git("worktree", "remove", "--force", str(path), cwd=repo)
            await git("worktree", "prune", cwd=repo)

    async def delete_branch(self, repo: Path, branch: str) -> None:
        """Delete a run branch. Only ``openagent discard`` calls this."""
        async with self._lock(repo):
            exists = await git(
                "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", cwd=repo, check=False
            )
            if exists.ok:
                await git("branch", "-D", branch, cwd=repo)

    async def merge_into(
        self, repo: Path, branch: str, expected_branch: str | None, message: str
    ) -> MergeResult:
        """Merge a run branch into the user's checked-out branch (``openagent merge``).

        Refuses when the user is on a different branch than the run started
        from, or has uncommitted changes. Never checks anything out.
        """
        async with self._lock(repo):
            state = await self.inspect(repo)
            if expected_branch is not None and state.branch != expected_branch:
                return MergeResult(
                    False,
                    f"the run started from {expected_branch!r} but "
                    f"{state.branch or 'a detached HEAD'!r}"
                    " is checked out; switch back yourself, then merge",
                )
            if state.dirty:
                return MergeResult(
                    False, "your working tree has uncommitted changes; commit or stash them first"
                )
            return await self.merge_branch(state.root, branch, message)

    @staticmethod
    async def diff_stat(repo: Path, base: str, branch: str) -> str:
        """Summarize what a run branch changed since it started."""
        result = await git("diff", "--stat", f"{base}...{branch}", cwd=repo, check=False)
        return result.stdout.strip()
