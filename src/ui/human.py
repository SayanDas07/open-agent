"""Asking you at the terminal (human nodes and permission escalation)."""

from __future__ import annotations

import asyncio
import sys

from rich.console import Console
from rich.text import Text

from src.engine.runner import HumanAnswer


class TerminalHuman:
    """Asks on the terminal; without one, answers ``None`` so the run waits.

    Questions from parallel nodes are asked one at a time.
    """

    def __init__(self, err: Console, interactive: bool | None = None) -> None:
        self._err = err
        self._interactive = sys.stdin.isatty() if interactive is None else interactive
        self._lock = asyncio.Lock()

    async def _input(self, prompt: str) -> str:
        self._err.print(Text(prompt, style="magenta"), end="")
        return (await asyncio.to_thread(sys.stdin.readline)).strip()

    async def ask(self, node_id: str, prompt: str) -> HumanAnswer | None:
        """Approve or reject, with an optional comment."""
        if not self._interactive:
            return None
        async with self._lock:
            self._err.print(Text(f"\n[{node_id}] {prompt}", style="bold magenta"))
            while True:
                answer = (await self._input("approve? [y/n] ")).lower()
                if answer in ("y", "yes", "n", "no"):
                    break
            comment = await self._input("comment (optional): ")
            return HumanAnswer(approved=answer.startswith("y"), comment=comment)

    async def confirm(self, question: str) -> bool | None:
        """Ask a yes/no question."""
        if not self._interactive:
            return None
        async with self._lock:
            self._err.print(Text(f"\n{question}", style="bold magenta"))
            return (await self._input("[y/N] ")).lower() in ("y", "yes")
