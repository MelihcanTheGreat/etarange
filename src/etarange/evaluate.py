"""Replay finished jobs and score the ranges people would have seen. Pure functions."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from etarange.estimator import DEFAULT, Timeline, Tuning, estimate, rounded, simple_average

CHECKPOINTS = tuple(i / 10 for i in range(1, 10))
TARGET = 0.8


@dataclass(frozen=True)
class Check:
    """One moment of one job. Errors and widths are fractions of the job's duration."""

    hit: bool
    raw_hit: bool  # the same before rounding for display
    low: float
    high: float
    error: float
    width: float
    simple_error: float | None


@dataclass(frozen=True)
class Report:
    jobs: int
    jobs_with_range: int
    moments: int
    shown: float
    coverage: float
    raw_coverage: float
    error: float
    width: float
    factor: float  # high / low, median
    compared: int
    error_compared: float
    simple_error: float


def check_job(run: Timeline, history: Sequence[Timeline], tuning: Tuning = DEFAULT) -> list[Check | None]:
    """Stop the replay at each checkpoint and compare with what then happened."""
    checks: list[Check | None] = []
    for fraction in CHECKPOINTS:
        so_far = run.until(fraction * run.elapsed)
        guess = estimate(so_far, history, tuning)
        if guess is None or not guess.whole_job:
            checks.append(None)
            continue
        actual = run.elapsed - so_far.elapsed
        low, high = rounded(guess.low, guess.high)
        simple = simple_average(so_far)
        checks.append(
            Check(
                hit=low <= actual <= high,
                raw_hit=guess.low <= actual <= guess.high,
                low=low,
                high=high,
                error=abs(guess.expected - actual) / run.elapsed,
                width=(high - low) / run.elapsed,
                simple_error=None if simple is None else abs(simple - actual) / run.elapsed,
            )
        )
    return checks


def _mean(values: Iterable[float]) -> float:
    values = list(values)
    return sum(values) / len(values) if values else float("nan")


def summarize(results: Sequence[Sequence[Check | None]]) -> Report:
    """Every job counts the same, however many moments had a range."""
    with_range = [[c for c in checks if c] for checks in results if any(checks)]

    def per_job(value: Callable[[Check], float], keep: Callable[[Check], bool] = lambda c: True) -> float:
        return _mean(_mean(value(c) for c in checks if keep(c)) for checks in with_range if any(map(keep, checks)))

    def comparable(check: Check) -> bool:
        return check.simple_error is not None

    factors = sorted(c.high / max(c.low, 1.0) for checks in with_range for c in checks)
    moments = sum(len(checks) for checks in results)
    return Report(
        jobs=len(results),
        jobs_with_range=len(with_range),
        moments=moments,
        shown=sum(len(checks) for checks in with_range) / moments if moments else 0.0,
        coverage=per_job(lambda c: c.hit),
        raw_coverage=per_job(lambda c: c.raw_hit),
        error=per_job(lambda c: c.error),
        width=per_job(lambda c: c.width),
        factor=factors[len(factors) // 2] if factors else float("nan"),
        compared=sum(any(map(comparable, checks)) for checks in with_range),
        error_compared=per_job(lambda c: c.error, comparable),
        simple_error=per_job(lambda c: c.simple_error, comparable),
    )
