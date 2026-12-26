"""Simulated runs with known endings. TUNING shapes the estimator, HELD_OUT only judges it.

usage: python tests/scenarios.py          print the scores
"""

import math
import random

from etarange.estimator import Point, Timeline, Track
from etarange.evaluate import check_job, summarize


def build(units, setup=0.0, style="finish", tail=0.0, percent=False):
    """Turn unit durations into the reports a job would have made."""
    at, points, total = setup, [], len(units)
    scale = (lambda n: 100 * n // total) if percent else (lambda n: n)
    limit = 100 if percent else total
    if style == "zero":
        points.append(Point(at, 0, limit))
    for number, seconds in enumerate(units, 1):
        if style == "start":  # "Epoch 1/10" printed when it begins
            points.append(Point(at, scale(number), limit))
        at += seconds
        if style != "start":
            points.append(Point(at, scale(number), limit))
    return Timeline(at + tail, (Track("", tuple(points)),))


def noise(r, sigma):
    return r.lognormvariate(0, sigma)


def common(r):
    """Number of units, seconds per unit, preparation, report style."""
    base = 10 ** r.uniform(0.3, 2.2)
    return r.choice([8, 12, 20, 29, 40, 80, 200]), base, base * r.choice([0, 0, 1, 3, 6]), r.choice(["finish", "zero"])


def steady(r):
    n, base, setup, style = common(r)
    sigma = r.choice([0.03, 0.1, 0.25])
    return build([base * noise(r, sigma) for _ in range(n)], setup, style)


def uneven_items(r):
    n, base, setup, style = common(r)
    return build([base * noise(r, r.uniform(0.4, 0.8)) for _ in range(n)], setup, style)


def slow_start(r):
    n, base, setup, style = common(r)
    extra, fade = r.uniform(0.5, 3), r.uniform(1, 4)
    return build([base * (1 + extra * math.exp(-i / fade)) * noise(r, 0.12) for i in range(n)], setup, style)


def slowing_down(r):
    n, base, setup, style = common(r)
    growth = r.uniform(0.5, 2)
    return build([base * (1 + growth * i / n) * noise(r, 0.12) for i in range(n)], setup, style)


def wandering(r):
    n, base, setup, style = common(r)
    level, units = 0.0, []
    for _ in range(n):
        level += r.gauss(0, 0.5 / math.sqrt(n))
        units.append(base * math.exp(level) * noise(r, 0.15))
    return build(units, setup, style)


def parallel_workers(r):
    """Several units finish almost together, then nothing for a while."""
    n, base, setup, style = common(r)
    workers = r.choice([2, 4])
    return build([base * noise(r, 0.2) if i % workers == 0 else base * 0.02 for i in range(n)], setup, style)


# --- shapes the constants were never fitted to ---


def quadratic(r):
    n, base, setup, style = common(r)
    growth = r.uniform(0.5, 2)
    return build([base * (1 + growth * (i / n) ** 2) * noise(r, 0.2) for i in range(n)], setup, style)


def sudden_change(r):
    n, base, setup, style = common(r)
    when, factor = r.uniform(0.2, 0.8) * n, r.choice([0.5, 0.65, 1.5, 2])
    return build([base * (factor if i > when else 1) * noise(r, 0.15) for i in range(n)], setup, style)


def two_kinds_of_items(r):
    n, base, setup, style = common(r)
    share, factor = r.uniform(0.1, 0.5), r.uniform(3, 6)
    return build([base * (factor if r.random() < share else 1) * noise(r, 0.1) for _ in range(n)], setup, style)


def announced_epochs(r):
    n, base, setup, _ = common(r)
    return build([base * noise(r, 0.08) for _ in range(n)], min(setup, base * 0.3), "start")


def percent_only(r):
    n, base, setup, _ = common(r)
    return build([base * noise(r, 0.2) for _ in range(n)], setup, percent=True)


def hidden_ending(r):
    """Work after the last unit that nobody announced."""
    n, base, setup, style = common(r)
    units = [base * noise(r, 0.15) for _ in range(n)]
    return build(units, setup, style, tail=sum(units) * r.uniform(0.05, 0.2))


TUNING = [steady, uneven_items, slow_start, slowing_down, wandering, parallel_workers]
HELD_OUT = [quadratic, sudden_change, two_kinds_of_items, announced_epochs, percent_only, hidden_ending]


def repeated(shape, r, runs):
    """The same job several times: same shape, a slightly different speed each time."""
    seed, scatter = r.random(), r.choice([0.1, 0.4])
    result = []
    for _ in range(runs):
        speed, run = noise(r, 0.12), shape(random.Random(seed))
        jitter = [noise(r, scatter) for _ in range(300)]
        at = previous = 0.0
        points = []
        for index, p in enumerate(run.tracks[0].points):
            at += (p.at - previous) * speed * jitter[index]
            previous = p.at
            points.append(Point(at, p.done, p.total))
        result.append(Timeline(at + (run.elapsed - previous) * speed, (Track("", tuple(points)),)))
    return result


def score(shapes, seeds, runs=0, tuning=None):
    extra = {"tuning": tuning} if tuning else {}
    results = []
    for shape in shapes:
        for seed in seeds:
            r = random.Random(f"{shape.__name__}-{seed}")
            if runs:
                *history, run = repeated(shape, r, runs + 1)
            else:
                history, run = [], shape(r)
            results.append(check_job(run, history, **extra))
    return summarize(results)


def main():
    print(f"{'scenario':<28}{'in range':>9}{'shown':>7}{'error':>7}{'simple':>8}{'width':>7}{'high/low':>9}")

    def row(name, s):
        print(
            f"{name:<28}{s.coverage:>9.0%}{s.shown:>7.0%}{s.error_compared:>7.1%}{s.simple_error:>8.1%}"
            f"{s.width:>7.0%}{s.factor:>9.2f}"
        )

    seeds = range(1000, 1100)
    for title, shapes in (("TUNING (new seeds)", TUNING), ("HELD OUT", HELD_OUT)):
        for shape in shapes:
            row("  " + shape.__name__, score([shape], seeds))
        row(title, score(shapes, seeds))
        for runs in (1, 5):
            row(f"  with {runs} earlier run(s)", score(shapes, range(1000, 1030), runs))


if __name__ == "__main__":
    main()
