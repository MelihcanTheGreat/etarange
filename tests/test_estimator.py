import io
import math
import random

import pytest
from rich.console import Console

import scenarios
from etarange import supervisor, ui
from etarange.estimator import Point, Timeline, Track, active_seconds, estimate, rounded, simple_average, thinned
from etarange.evaluate import check_job, summarize
from etarange.progress import Progress
from etarange.store import DONE, SLEEP, Store


def test_model_loading_and_slow_first_units():
    """Real case: 4 of 29 units after 5m55s. The simple average said 37 min, about 16 were left.

    The per-unit times are representative; only the totals were recorded.
    """
    run = scenarios.build([95, 60, 42, 38] + [38] * 25, setup=120)
    so_far = run.until(355)
    left = run.elapsed - 355
    assert left == pytest.approx(16 * 60, rel=0.02)
    assert simple_average(so_far) == pytest.approx(37 * 60, rel=0.01)
    guess = estimate(so_far)
    assert guess.low <= left <= guess.high
    assert guess.high < 30 * 60 and guess.high / guess.low < 2.5
    assert abs(guess.expected - left) < 0.25 * abs(simple_average(so_far) - left)


def test_too_early_is_admitted():
    run = scenarios.build([60] * 20, setup=100)
    assert estimate(run.until(50)) is None
    assert estimate(run.until(170)) is None
    assert estimate(run.until(230)) is None, "one measured unit is not a pace"
    assert estimate(run.until(400)) is not None


def test_no_progress_and_no_history_gives_nothing():
    assert estimate(Timeline(500)) is None
    assert estimate(Timeline(500, (Track("", (Point(5, 1, None), Point(9, 2, None), Point(12, 3, None))),))) is None


def test_preparation_is_not_part_of_the_pace():
    quick, slow = (scenarios.build([10] * 40, setup=s, style="zero") for s in (0, 900))
    left = [estimate(run.until(setup + 100)).expected for run, setup in ((quick, 0), (slow, 900))]
    assert left[0] == pytest.approx(left[1]) == pytest.approx(300, rel=0.1)


def test_recent_pace_matters_more():
    run = scenarios.build([60] * 10 + [20] * 30)
    guess = estimate(run.until(10 * 60 + 10 * 20))
    assert guess.expected == pytest.approx(20 * 20, rel=0.25)


def test_a_stuck_unit_raises_the_estimate():
    points = Track("", tuple(Point(10.0 * i, i, 20) for i in range(11)))
    assert estimate(Timeline(130, (points,))).expected > 1.2 * estimate(Timeline(101, (points,))).expected
    assert estimate(Timeline(1000, (points,))) is None, "anything could be going on"


def test_parallel_workers_still_get_an_estimate():
    run = scenarios.build([40 if i % 4 == 0 else 0.5 for i in range(40)])
    guess = estimate(run.until(run.elapsed / 2 + 1))
    assert guess.low < run.elapsed / 2 < guess.high


def test_history_without_progress():
    history = [Timeline(t) for t in (580, 600, 640)]
    guess = estimate(Timeline(100), history)
    assert guess.low < 500 < guess.high and guess.runs == 3
    assert estimate(Timeline(5000), history) is None, "longer than ever before"


def two_steps(load, render, elapsed_scale=1.0):
    a = tuple(Point(load * i, i, 5) for i in range(6))
    start = 5 * load
    b = tuple(Point(start + render * i, i, 10) for i in range(11))
    return Timeline(start + 10 * render + 30, (Track("load", a), Track("render", b)))


def test_steps_are_estimated_separately():
    run = two_steps(10, 100).until(35)
    alone = estimate(run)
    assert alone.high < 60, "only the current step is known"
    guess = estimate(run, [two_steps(10, 100), two_steps(11, 95)])
    left = 15 + 1000 + 30
    assert guess.whole_job and guess.low < left < guess.high


def test_a_second_step_without_history_is_labelled():
    guess = estimate(two_steps(10, 100).until(50 + 450))
    assert not guess.whole_job


def test_epochs_win_over_batches():
    epochs = tuple(Point(100.0 * i, i + 1, 10) for i in range(4))
    batches = tuple(Point(100.0 * e + 10 * b, b, 10) for e in range(4) for b in range(1, 11))[:35]
    guess = estimate(Timeline(351, (Track("epoch", epochs), Track("batch", batches))))
    assert guess.low < 649 < guess.high, "epoch 4 of 10 has begun, not finished"


def test_different_size_than_last_time():
    history = [scenarios.build([10] * 20, setup=50, style="zero")] * 2
    run = scenarios.build([10] * 60, setup=50, style="zero")
    guess = estimate(run.until(51), history)
    assert guess.low < 600 < guess.high


@pytest.mark.parametrize("shape", scenarios.TUNING + scenarios.HELD_OUT)
def test_ranges_are_always_sane(shape):
    for seed in range(15):
        run = shape(random.Random(seed))
        for i in range(0, 21):
            guess = estimate(run.until(run.elapsed * i / 20))
            if guess:
                assert 0 <= guess.low <= guess.expected <= guess.high < math.inf


def test_quality_does_not_regress():
    """Floors a little under the measured scores; tests/scenarios.py prints the full table."""
    seen = scenarios.score(scenarios.TUNING, range(2000, 2025))
    unseen = scenarios.score(scenarios.HELD_OUT, range(2000, 2025))
    repeated = scenarios.score(scenarios.HELD_OUT, range(2000, 2015), runs=3)
    assert seen.coverage > 0.70 and unseen.coverage > 0.60 and repeated.coverage > 0.70
    for report in (seen, unseen, repeated):
        assert report.error_compared < 0.8 * report.simple_error
        assert report.width < 0.45


def test_active_seconds():
    assert active_seconds(100, 200, []) == 100
    assert active_seconds(100, 200, [(120, 150)]) == 70
    assert active_seconds(100, 200, [(120, 150), (140, 160)]) == 60, "overlaps count once"
    assert active_seconds(100, 200, [(150, None)]) == 50, "still waiting"
    assert active_seconds(100, 200, [(50, 110), (190, 300), (250, 260)]) == 80


@pytest.mark.parametrize(
    "low, high, text",
    [
        (841, 1392, "15-25 min"), (614, 1130, "10-19 min"), (42, 71, "40-70 s"), (13, 17, "12-18 s"), (31, 48, "30-50 s"), (0, 130, "under 2 min"),
        (2, 4, "2-4 s"), (0, 3, "under 4 s"), (6500, 9100, "1h 50m - 2h 30m"), (725, 726, "12-13 min"),
    ],
)  # fmt: skip
def test_ranges_are_readable(low, high, text):
    assert ui.format_range(low, high) == text


def test_the_clock_matches_the_range():
    import time

    noon = time.mktime((2026, 5, 4, 12, 0, 0, 0, 0, -1))
    assert ui.format_clock(840, 1380, noon) == "ends 12:15-12:25"
    assert ui.format_clock(20, 50, noon) == "", "seconds need no clock"
    assert ui.format_clock(11.5 * 3600, 13 * 3600, noon) == "ends 05.05. 00:00 - 05.05. 01:00"


def test_rounding_never_collapses():
    for low in range(0, 40_000, 37):
        a, b = rounded(low, low * 1.01)
        assert a < b


def record(store, name, units, setup=0.0, status=DONE):
    """Write a finished job straight into the database with made-up times."""
    job = store.create_job(name, ".", "x")
    store.set_running(job.id, 1, None)
    base = store.job(job.id).started_at - 100_000 + job.id * 5000
    store._db.execute("UPDATE jobs SET started_at = ? WHERE id = ?", (base, job.id))
    at = base + setup
    for number, seconds in enumerate(units, 1):
        at += seconds
        store.record(job.id, Progress(number, len(units)), "line", at)
    if status:
        store.finish(job.id, status, 0, at=at)
    return store.job(job.id), at


def test_waiting_and_sleep_do_not_count(tmp_path):
    store = Store(tmp_path)
    job, end = record(store, "a", [10] * 10)
    store._db.execute(
        "INSERT INTO pauses (job_id, reason, started_at, ended_at) VALUES (?, '', ?, ?)", (job.id, end - 45, end - 25)
    )
    store.add_sleep(job.id, end - 30, end - 15)
    run = store.timeline(job, end)
    assert run.elapsed == pytest.approx(70)
    assert run.tracks[0].points[-1].at == pytest.approx(70)
    assert [p.kind for p in store.pauses(job.id)] == ["user", SLEEP]
    store.close()


def test_history_is_the_same_job_only(tmp_path):
    store = Store(tmp_path)
    first, _ = record(store, "video", [10] * 5)
    record(store, "other", [10] * 5)
    record(store, "video", [10] * 3, status="error")
    current, _ = record(store, "video", [10] * 2, status=None)
    assert [job.id for job in store.earlier_runs(current)] == [first.id]
    assert store.history(current)[0].elapsed == pytest.approx(50)
    store.close()


def test_long_jobs_keep_a_bounded_trace(tmp_path):
    store = Store(tmp_path)
    store._db.execute("PRAGMA synchronous = OFF")
    job, end = record(store, "long", [0.5] * 20_000)
    points = store.timeline(job, end).tracks[0].points
    assert len(points) < 3500 and points[-1].done == 20_000
    assert estimate(store.timeline(job, end).until(5000)).expected == pytest.approx(5000, rel=0.1)
    store.close()


def test_thinning_keeps_restarts_and_the_estimate():
    points = tuple(Point(10.0 * r + i / 100, i, 1000) for r in range(3) for i in range(1001))
    small = thinned(Timeline(30, (Track("", points),)))
    dones = [p.done for p in small.tracks[0].points]
    assert len(dones) < 600 and sum(b < a for a, b in zip(dones, dones[1:])) == 2 and dones[-1] == 1000
    history = [scenarios.build([1 + i / 3000 for i in range(3000)]) for _ in range(3)]
    run = history[0].until(1000)
    exact, quick = estimate(run, history), estimate(run, [thinned(h) for h in history])
    assert quick.expected == pytest.approx(exact.expected, rel=0.03)


def test_a_long_gap_between_polls_is_sleep(tmp_path, monkeypatch):
    import sys

    monkeypatch.setattr(supervisor, "SLEEP_GAP", -1.0)
    store = Store(tmp_path)
    job = store.create_job("a", ".", "x")
    supervisor.supervise(store, job.id, [sys.executable, "-c", "import time; time.sleep(.6)"], str(tmp_path))
    assert {pause.kind for pause in store.pauses(job.id)} == {SLEEP}
    store.close()


def test_eval_uses_only_what_was_known(tmp_path, cli):
    store = Store(cli.root)
    for _ in range(3):
        record(store, "video", [30, 12, 10, 10, 10, 10, 10, 10, 10, 10], setup=40)
    record(store, "blink", [0.1] * 5)
    store.close()
    output = cli("eval").stdout
    assert "3 finished jobs replayed" in output and "1 shorter than 10 s skipped" in output, output
    assert "SIMPLE AVERAGE" in output and "rough hint" in output
    assert "No job had enough information" in cli("eval", "--name", "nothing").stdout


def test_missed_target_is_said_out_loud():
    run = scenarios.build([10] * 10 + [30] * 10)
    console = Console(file=io.StringIO(), width=100)
    console.print(ui.eval_table(summarize([check_job(run, [])])))
    assert "Target missed" in console.file.getvalue()


def test_a_reader_that_stops_early_causes_no_traceback(cli):
    import subprocess
    import sys

    store = Store(cli.root)
    for _ in range(300):
        store.finish(store.create_job("x" * 60, ".", "x").id, DONE, 0)
    store.close()
    reader = f'"{sys.executable}" -m etarange list | "{sys.executable}" -c "pass"'
    result = subprocess.run(reader, shell=True, env=cli.env, capture_output=True, text=True, timeout=30)
    assert "Traceback" not in result.stderr and "Exception" not in result.stderr


def test_window_shows_the_range(cli):
    from conftest import FAKE_AUDIO
    import sys

    cli("run", "--name", "ses", "--no-window", "--", sys.executable, FAKE_AUDIO, 12, 0.5)
    cli.wait(lambda: cli.steps() and cli.steps()[0].done >= 5)
    output = cli("watch").stdout
    assert "left " in output and (" s " in output.split("left ")[1].splitlines()[0])
    cli.wait_end()
    assert "left " not in cli("watch").stdout
    cli("run", "--name", "ses", "--no-window", "--", sys.executable, "-c", "import time; time.sleep(4)")
    assert "with 1 earlier run" in cli("watch").stdout, "history is used even without progress"
    cli.wait_end(2)
