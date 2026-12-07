"""Port for "now", so lateness logic can be tested at any date."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    """Source of the current time."""

    def now(self) -> datetime:
        """Current time, timezone-aware."""
        ...

    def today(self) -> date:
        """Current local date."""
        ...


class SystemClock:
    """The real clock: ``now`` in UTC, ``today`` in the machine's local timezone."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def today(self) -> date:
        return datetime.now().astimezone().date()
