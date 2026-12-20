"""Human-friendly durations."""

from __future__ import annotations

import re

from src.utils.errors import UserError

_UNITS = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
_FULL = re.compile(r"^(?:\d+(?:ms|h|m|s))+$")
_PART = re.compile(r"(\d+)(ms|h|m|s)")


def parse_duration(text: str) -> float:
    """Parse ``20m``, ``90s``, ``1h30m`` or ``500ms`` into seconds.

    Raises
    ------
    UserError
        If the text is not a positive duration.
    """
    stripped = text.strip()
    if not _FULL.fullmatch(stripped):
        raise UserError(f'invalid duration "{text}" (examples: 20m, 90s, 1h30m)')
    total = sum(int(amount) * _UNITS[unit] for amount, unit in _PART.findall(stripped))
    if total <= 0:
        raise UserError(f'duration must be greater than zero: "{text}"')
    return total


def format_duration(seconds: float) -> str:
    """Format seconds for humans: ``850ms``, ``12.3s``, ``4m 05s``."""
    if seconds < 1:
        return f"{round(seconds * 1000)}ms"
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}m {rest:02d}s"
