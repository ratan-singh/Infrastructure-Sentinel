"""Time source.

Everything time-dependent takes a `Clock`, so tests can use fixed, exact instants instead of sleeping.
All instants are timezone-aware UTC; a naive datetime is a programming error.
"""

from __future__ import annotations

import datetime as dt
from typing import Protocol

UTC = dt.UTC


class Clock(Protocol):
    def now(self) -> dt.datetime: ...


class SystemClock:
    def now(self) -> dt.datetime:
        return dt.datetime.now(UTC)


class FixedClock:
    """A clock that only moves when told to (tests)."""

    def __init__(self, at: dt.datetime) -> None:
        require_aware(at, "FixedClock start")
        self._now = at

    def now(self) -> dt.datetime:
        return self._now

    def set(self, at: dt.datetime) -> None:
        require_aware(at, "FixedClock.set")
        self._now = at

    def advance(self, delta: dt.timedelta) -> dt.datetime:
        self._now = self._now + delta
        return self._now


def require_aware(value: dt.datetime, what: str = "datetime") -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{what} must be timezone-aware")


def isoformat_z(value: dt.datetime) -> str:
    """UTC, second precision, 'Z' suffix: 2026-11-24T10:00:00Z."""
    require_aware(value)
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
