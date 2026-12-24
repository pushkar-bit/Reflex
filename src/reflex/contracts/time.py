"""Monotonic clock and timestamp utilities for Project Reflex."""

from __future__ import annotations

import time
from datetime import datetime, timezone


def monotonic_ns() -> int:
    """Return the current monotonic clock value in nanoseconds."""
    return time.monotonic_ns()


def monotonic_ms() -> float:
    """Return the current monotonic clock value in milliseconds."""
    return time.monotonic_ns() / 1_000_000.0


def elapsed_ms(start_ns: int, end_ns: int | None = None) -> float:
    """Compute elapsed milliseconds between two monotonic nanosecond timestamps."""
    resolved_end = monotonic_ns() if end_ns is None else end_ns
    if resolved_end < start_ns:
        raise ValueError(
            f"Monotonic clock regression: end_ns ({resolved_end}) < start_ns ({start_ns})"
        )
    return (resolved_end - start_ns) / 1_000_000.0


def utc_iso_now() -> str:
    """Return an ISO-8601 UTC timestamp for human-readable logs only."""
    return datetime.now(timezone.utc).isoformat()
