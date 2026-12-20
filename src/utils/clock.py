"""Timestamps, always UTC ISO 8601 so they sort as text."""

from __future__ import annotations

from datetime import UTC, datetime


def utc_now() -> str:
    """Return the current time, e.g. ``2026-12-20T01:30:00.123+00:00``."""
    return datetime.now(UTC).isoformat(timespec="milliseconds")
