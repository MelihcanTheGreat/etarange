"""How much longer will it take? Pure functions: no clock, no files, no UI.

All times are *active* seconds since the job started; time spent waiting for the
user or asleep is removed before it gets here.

The pace comes from finished units only, so preparation (loading a model, say) is
never mistaken for work. Recent units count more. Earlier runs of the same job
show how the pace usually develops and what follows the current step. The result
is a range meant to contain the truth about 80% of the time, or nothing at all.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple


class Point(NamedTuple):
    at: float
    done: int
    total: int | None


@dataclass(frozen=True)
class Track:
    """One step's reports in time order."""

    name: str
    points: tuple[Point, ...]


@dataclass(frozen=True)
class Timeline:
    """A run so far, or a finished one if elapsed is its full duration."""

    elapsed: float
    tracks: tuple[Track, ...] = ()

    def until(self, at: float) -> Timeline:
        """What was known at an earlier moment."""
        cut = (Track(t.name, tuple(p for p in t.points if p.at <= at)) for t in self.tracks)
        return Timeline(at, tuple(track for track in cut if track.points))


def thinned(run: Timeline, keep: int = 250) -> Timeline:
    """A coarser copy for quick comparison. Restarts of a bar are always kept."""

    def thin(points: tuple[Point, ...]) -> tuple[Point, ...]:
        every, last = max(1, len(points) // keep), len(points) - 1
        return tuple(
            p
            for i, p in enumerate(points)
            if i % every == 0 or i == last or p.done < points[i - 1].done or points[i + 1].done < p.done
        )

    return Timeline(run.elapsed, tuple(Track(t.name, thin(t.points)) for t in run.tracks))


@dataclass(frozen=True)
class Estimate:
    low: float
    high: float
    expected: float
    whole_job: bool  # False: only the current step, what follows is unknown
    runs: int  # earlier runs that contributed


@dataclass(frozen=True)
class Tuning:
    """Fitted on the tuning scenarios in tests/scenarios.py, never on the held-out ones."""

    half_life: float = 0.14  # of the observed blocks, for forgetting old pace
    first_weight: float = 0.2  # the first unit often still includes warming up
    noise: float = 0.6  # assumed scatter of unit times until observed
    noise_weight: float = 2.0
    drift: float = 0.23  # how far the pace may wander over the remaining work
    trend: float = 0.3  # how much of a slowdown is expected to continue
    z_low: float = 1.6  # early units tend to be the slow ones, so the truth is more often below
    z_high: float = 1.05


DEFAULT = Tuning()
MIN_BLOCKS = 2
MAX_SPREAD = 4.0  # a range wider than this factor helps nobody
_MAX_BLOCKS = 120
_RUN_NOISE = 0.2  # assumed scatter between runs until observed


class _Block(NamedTuple):
    seconds: float
    units: float


@dataclass(frozen=True)
class _View:
    """A track reduced to what matters: finished work, pace, and the open unit."""

    done: int
    total: int
    last_at: float
    blocks: tuple[_Block, ...]
    first_clean: bool  # the first block had a known start
    points: tuple[Point, ...]


def _view(track: Track, begins_after: float = 0.0) -> _View | None:
    points = list(track.points)
    for index in range(len(points) - 1, 0, -1):
        if points[index].done < points[index - 1].done:  # the bar restarted
            points, begins_after = points[index:], points[index - 1].at
            break
    total = points[-1].total
    if not total:
        return None
    blocks, start = [], points[0]
    for point in points[1:]:
        if point.done > start.done:
            blocks.append(_Block(max(point.at - start.at, 1e-3), point.done - start.done))
            start = point
    # "Epoch 1/10" may be printed when the epoch starts. If the first unit seems to have
    # taken next to no time, the number names the unit in progress, not a finished one.
    if points[0].done == 1 and len(blocks) >= MIN_BLOCKS:
        typical = sorted(b.seconds / b.units for b in blocks)[len(blocks) // 2]
        if points[0].at - begins_after < 0.5 * typical:
            points = [Point(p.at, p.done - 1, p.total) for p in points]
    return _View(points[-1].done, total, start.at, _merge(_join_bursts(blocks)), points[0].done == 0, tuple(points))


def _join_bursts(blocks: list[_Block]) -> list[_Block]:
    """Parallel workers finish several units at once: one wait produced all of them."""
    if len(blocks) < 3:
        return blocks
    instant = 0.1 * sum(b.seconds for b in blocks) / len(blocks)
    joined = blocks[:1]
    for block in blocks[1:]:
        if block.seconds < instant:
            joined[-1] = _Block(joined[-1].seconds + block.seconds, joined[-1].units + block.units)
        else:
            joined.append(block)
    return joined


def _merge(blocks: list[_Block]) -> tuple[_Block, ...]:
    size = math.ceil(len(blocks) / _MAX_BLOCKS)
    if size <= 1:
        return tuple(blocks)
    groups = (blocks[i : i + size] for i in range(0, len(blocks), size))
    return tuple(_Block(sum(b.seconds for b in g), sum(b.units for b in g)) for g in groups)


def _left_at_pace(pace: float, units: float, since: float) -> float:
    """Time for the remaining units, given how long the current one already took."""
    return pace * (units - 1) + max(pace - since, 0.1 * pace)


def _from_pace(view: _View, elapsed: float, tuning: Tuning) -> tuple[float, float] | None:
    """(expected seconds, relative spread) from this run alone."""
    blocks = list(view.blocks)
    if len(blocks) < MIN_BLOCKS:
        return None
    units_left = view.total - view.done
    size = sum(b.units for b in blocks) / len(blocks)
    since = elapsed - view.last_at

    half_life = max(1.5, tuning.half_life * len(blocks))
    weights = [0.5 ** ((len(blocks) - 1 - i) / half_life) for i in range(len(blocks))]
    if view.first_clean:
        weights[0] *= tuning.first_weight
    pace = sum(w * b.seconds for w, b in zip(weights, blocks)) / sum(w * b.units for w, b in zip(weights, blocks))
    if since > pace * size:  # the open unit is already slower than usual, and it is evidence too
        blocks.append(_Block(since, size))
        weights.append(1.0)
        pace = sum(w * b.seconds for w, b in zip(weights, blocks)) / sum(w * b.units for w, b in zip(weights, blocks))

    weight = sum(weights)
    effective = weight**2 / sum(w * w for w in weights)
    logs = [math.log(b.seconds / b.units) for b in blocks]
    center = sum(w * y for w, y in zip(weights, logs)) / weight
    scatter = sum(w * (y - center) ** 2 for w, y in zip(weights, logs)) / weight
    variance = (effective * scatter + tuning.noise_weight * tuning.noise**2) / (effective + tuning.noise_weight)

    blocks_left = max(1.0, units_left / size)
    ahead = blocks_left / len(blocks)
    pace *= math.exp(_slowdown(logs, blocks_left, tuning))
    spread = math.sqrt(variance * (1 / effective + 1 / blocks_left) + tuning.drift**2 * ahead / (1 + ahead))
    return _left_at_pace(pace, units_left, since), spread


def _slowdown(logs: list[float], blocks_left: float, tuning: Tuning) -> float:
    """Expected log growth of unit time. Speed-ups are ignored: warming up ends, slowing down may not."""
    count = len(logs)
    if count < 4:
        return 0.0
    middle, mean = (count - 1) / 2, sum(logs) / count
    sxx = sum((i - middle) ** 2 for i in range(count))
    slope = sum((i - middle) * (y - mean) for i, y in enumerate(logs)) / sxx
    if slope <= 0:
        return 0.0
    residual = sum((y - mean - slope * (i - middle)) ** 2 for i, y in enumerate(logs)) / (count - 2)
    certainty = slope**2 / (slope**2 + 4 * (residual + 1e-4) / sxx)
    return min(tuning.trend * certainty * slope * min(blocks_left, 2 * count) / 2, math.log(2.5))


def _views(run: Timeline) -> list[tuple[Track, _View]]:
    result, previous_end = [], 0.0
    for track in run.tracks:
        view = _view(track, previous_end)
        previous_end = max(previous_end, track.points[-1].at)
        if view:
            result.append((track, view))
    return result


def _current(run: Timeline) -> tuple[Track, _View] | None:
    """The step that determines the end: the outermost unfinished one that is still moving."""
    views = _views(run)
    for index, (track, view) in enumerate(views):
        later = [other for other, _ in views[index + 1 :]]
        if view.done < view.total and all(track.points[-1].at >= other.points[0].at for other in later):
            return track, view
    return None


class _Past(NamedTuple):
    per_unit: float  # seconds per remaining unit from the same position on
    after: float  # seconds between the end of this step and the end of the job
    surprise: float | None  # log(actual / what the pace alone would have said there)


def _compare(past: Timeline, name: str, fraction: float, tuning: Tuning) -> _Past | None:
    view = next((v for t, v in _views(past) if t.name == name), None)
    if view is None:
        return None
    reached = next((p for p in view.points if p.done >= fraction * view.total), None)
    end = next((p.at for p in view.points if p.done >= view.total), past.elapsed)
    if reached is None or reached.done >= view.total or end <= reached.at:
        return None
    left = end - reached.at
    surprise = None
    before = _view(Track(name, tuple(p for p in view.points if p.at <= reached.at)), -math.inf)
    if before and (guess := _from_pace(before, reached.at, tuning)):
        surprise = math.log(left / guess[0])
    return _Past(left / (view.total - reached.done), past.elapsed - end, surprise)


def _spread_between(values: Sequence[float], prior: float, weight: float = 1.0) -> tuple[float, float]:
    """Mean and predictive variance of a few runs, leaning on a prior variance."""
    mean = sum(values) / len(values)
    variance = (sum((v - mean) ** 2 for v in values) + weight * prior) / (len(values) - 1 + weight)
    return mean, variance * (1 + 1 / len(values))


def _from_totals(run: Timeline, history: Sequence[Timeline], tuning: Tuning) -> Estimate | None:
    """Without usable progress, earlier durations are all there is."""
    durations = [math.log(past.elapsed) for past in history if past.elapsed > 0]
    if not durations:
        return None
    mean, variance = _spread_between(durations, _RUN_NOISE**2)
    spread = math.sqrt(variance)
    high = math.exp(mean + tuning.z_high * spread) - run.elapsed
    if high <= 0:
        return None  # longer than ever before: anything we say would be made up
    low = max(0.0, math.exp(mean - tuning.z_low * spread) - run.elapsed)
    expected = min(max(math.exp(mean) - run.elapsed, low), high)
    return Estimate(low, high, expected, True, len(durations))


def estimate(run: Timeline, history: Sequence[Timeline] = (), tuning: Tuning = DEFAULT) -> Estimate | None:
    """The likely range of remaining active seconds, or None when it is too early to tell."""
    current = _current(run)
    if current is None:
        return _from_totals(run, history, tuning)
    track, view = current
    units_left = view.total - view.done
    since = run.elapsed - view.last_at
    own = _from_pace(view, run.elapsed, tuning)
    pasts = [p for h in history if (p := _compare(h, track.name, view.done / view.total, tuning))]
    if not pasts:
        if own is None:
            return None
        expected, spread = own
        return _finish(expected, spread, len(run.tracks) == 1, 0, tuning)

    mean, variance = _spread_between([math.log(p.per_unit) for p in pasts], _RUN_NOISE**2)
    expected = _left_at_pace(math.exp(mean), units_left, since)
    if own:
        center, own_variance = math.log(own[0]), own[1] ** 2
        if surprises := [p.surprise for p in pasts if p.surprise is not None]:
            # How the pace usually develops from here, trusted more with every run.
            shift, own_variance = _spread_between(surprises, own_variance)
            center += shift * len(surprises) / (len(surprises) + 0.5)
        share = variance / (variance + own_variance)
        gap = center - math.log(expected)
        expected = math.exp(math.log(expected) + share * gap)
        variance = share * own_variance + share * (1 - share) * gap**2
    after = sum(p.after for p in pasts) / len(pasts)
    after_variance = sum((p.after - after) ** 2 for p in pasts) / len(pasts) + (_RUN_NOISE * after) ** 2
    whole = expected + after
    spread = math.sqrt(expected**2 * variance + after_variance) / whole
    return _finish(whole, spread, True, len(pasts), tuning)


def _finish(expected: float, spread: float, whole_job: bool, runs: int, tuning: Tuning) -> Estimate | None:
    low, high = expected * math.exp(-tuning.z_low * spread), expected * math.exp(tuning.z_high * spread)
    if high / low > MAX_SPREAD:
        return None
    return Estimate(low, high, expected, whole_job, runs)


def simple_average(run: Timeline) -> float | None:
    """The usual ETA, elapsed / done * remaining, for comparison only."""
    current = _current(run)
    if current is None or current[0].points[-1].done == 0:
        return None
    last = current[0].points[-1]
    return run.elapsed / last.done * (last.total - last.done)


# --- time that counts and time that is shown ---------------------------------


def active_seconds(start: float, at: float, pauses: Sequence[tuple[float, float | None]]) -> float:
    """Seconds between two moments, without (possibly overlapping or open) pauses."""
    paused, covered = 0.0, start
    for begin, end in sorted(pauses, key=lambda pause: pause[0]):
        begin, end = max(begin, covered), min(at if end is None else end, at)
        if end > begin:
            paused += end - begin
            covered = end
    return max(0.0, at - start - paused)


_GRID = ((20, 2), (60, 5), (120, 10), (20 * 60, 60), (3600, 300), (3 * 3600, 600), (10 * 3600, 1800), (math.inf, 3600))


def rounded(low: float, high: float) -> tuple[int, int]:
    """Round to steps a person would use. The ends never collapse into one number."""
    step = next(step for limit, step in _GRID if high < limit)
    first, last = round(low / step) * step, math.floor(high / step + 0.5) * step
    return (first, last) if last > first else (first, first + step)
