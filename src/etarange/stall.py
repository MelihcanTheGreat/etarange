"""Decide whether a silent job may be stuck. No clock and no I/O of its own."""

from __future__ import annotations

FIRST_LIMIT = 600.0  # nothing is known about the job's rhythm yet
SHORTEST_LIMIT = 120.0
SILENCE_FACTOR = 4.0  # times the longest silence so far
BUSY_FACTOR = 5.0  # extra patience while it still uses the processor
BUSY_SHARE = 0.02  # of one core
CPU_WINDOW = 10.0
MIN_SIGNS = 3


class StallDetector:
    """Compares the current silence with the job's own habits.

    A job that is silent but computing is given more time, because many programs
    work for long stretches without a word.
    """

    def __init__(self, now: float) -> None:
        self._last_sign = now
        self._signs = 0
        self._longest = 0.0
        self._busy_at = now
        self._cpu_mark: tuple[float, float] | None = None
        self._cpu_known = False

    def sign(self, now: float) -> None:
        """The job printed something or reported progress."""
        if self._signs:
            self._longest = max(self._longest, now - self._last_sign)
        self._signs += 1
        self._last_sign = now

    def restart_clock(self, now: float) -> None:
        """Silence while waiting for the user or asleep means nothing."""
        self._last_sign = self._busy_at = now
        self._cpu_mark = None

    def stalled(self, now: float, cpu_seconds: float | None) -> bool:
        self._measure(now, cpu_seconds)
        silent = now - self._last_sign
        limit = max(SHORTEST_LIMIT, SILENCE_FACTOR * self._longest) if self._signs >= MIN_SIGNS else FIRST_LIMIT
        if silent < limit:
            return False
        if not self._cpu_known:
            return silent >= 2 * limit
        return now - self._busy_at >= limit or (self._signs >= MIN_SIGNS and silent >= BUSY_FACTOR * limit)

    def _measure(self, now: float, cpu_seconds: float | None) -> None:
        if cpu_seconds is None:
            return
        self._cpu_known = True
        if self._cpu_mark is None:
            self._cpu_mark = (now, cpu_seconds)
        elif now - self._cpu_mark[0] >= CPU_WINDOW:
            since, before = self._cpu_mark
            if cpu_seconds - before >= BUSY_SHARE * (now - since):
                self._busy_at = now
            self._cpu_mark = (now, cpu_seconds)
