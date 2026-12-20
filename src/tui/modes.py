"""The three chat modes, mapped onto openagent's permission levels."""

from __future__ import annotations

from enum import StrEnum

from src.adapters.base import PermissionLevel


class Mode(StrEnum):
    """How much the agent may do without asking.

    - ``PLAN``: look only; edits and commands are refused.
    - ``MANUAL``: edits allowed; you are asked before commands, moves and deletes.
    - ``AUTO``: everything allowed, nothing asked.
    """

    PLAN = "plan"
    MANUAL = "manual"
    AUTO = "auto"

    @property
    def level(self) -> PermissionLevel:
        """The permission level this mode runs at."""
        return {
            Mode.PLAN: PermissionLevel.READ,
            Mode.MANUAL: PermissionLevel.EDIT,
            Mode.AUTO: PermissionLevel.FULL,
        }[self]

    def next(self) -> Mode:
        """Return the mode Shift+Tab moves to."""
        order = list(Mode)
        return order[(order.index(self) + 1) % len(order)]
