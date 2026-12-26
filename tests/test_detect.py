import time

import pytest

from etarange.detect import Detector
from etarange.progress import Progress


def run(*lines):
    """Final (step, done, total) of every believed series."""
    detector, state = Detector(), {}
    for at, line in enumerate(lines):
        for _, p in detector.feed(line, at):
            state[p.step] = (p.done, p.total)
    return state


@pytest.mark.parametrize(
    "line, expected",
    [
        ("  0%|          | 0/40 [00:00<?, ?it/s]", {"": (0, 40)}),
        ("Loading a.wav:  33%|###3      | 14/40 [00:12<00:20,  1.25it/s, loss=0.5]", {"": (14, 40)}),
        (" 35%|███▌      | 14/40 [1:02:12<2:00:20, 1.25it/s]", {"": (14, 40)}),
        (" 33%|###3      | 1.00M/3.00M [00:00<00:00, 8.28MB/s]", {"": (33, 100)}),
        ("14file [00:10,  1.32file/s]", {"": (14, None)}),
        ("[12/40] ses.wav", {"": (12, 40)}),
        ("Epoch 3/10", {"epoch": (3, 10)}),
        ("2026-12-27 10:00:01 INFO Epoch 3/10 - loss 0.2", {"epoch": (3, 10)}),
        ("Epoch 3/10, batch 5/100", {"epoch": (3, 10), "batch": (5, 100)}),
        ("step 5 of 10", {"step": (5, 10)}),
        ("DOSYA 5/10", {"dosya": (5, 10)}),
        ("12/40 [=====>......] - ETA: 3s", {"": (12, 40)}),
        ("[ 35%] Building CXX object memory.cpp", {"": (35, 100)}),
        ("tests/test_a.py ........   [ 35%]", {"": (35, 100)}),
        ("%35 tamamlandı", {"": (35, 100)}),
        ("İlerleme: %35,5", {"": (35, 100)}),
        ("progress 35.7 %", {"": (35, 100)}),
    ],
)
def test_clear_progress_counts_at_once(line, expected):
    assert run(line) == expected


@pytest.mark.parametrize(
    "lines",
    [
        ["27/12/2026 start", "28/12/2026 next"],
        ["2026/12/27", "2026/12/28"],
        ["05/12 23:59 saved", "06/12 00:01 saved"],
        ["[05/12 23:59:10] saved", "[06/12 00:01:10] saved"],
        ["version 1.2/3", "version 1.3/3"],
        ["v1/3", "v2/3"],
        [r"C:\data\1/20", r"C:\data\2/20"],
        ["out/1/20/a.png", "out/2/20/a.png"],
        ["https://x.io/1/20", "https://x.io/2/20"],
        ["10.0.0.1/24", "10.0.0.2/24"],
        ["available 24/7"],
        ["took 3/4 of the time"],
        ["retry 1/5", "retry 2/5", "retry 3/5"],
        ["attempt 1 of 5", "attempt 2 of 5"],
        ["rank 0/8", "rank 1/8", "rank 2/8"],
        ["3/4 passed", "4/4 passed"],
        ["accuracy: 80%", "accuracy: 85%", "accuracy: 90%", "accuracy: 91%"],
        ["CPU usage 10%", "CPU usage 20%", "CPU usage 30%"],
        ["accuracy on validation: 80%", "accuracy on validation: 85%", "accuracy on validation: 90%"],
        ["disk 80% full", "disk 85% full", "disk 90% full"],
        ['"logTime": "1223/162604"', '"logTime": "1224/162604"'],
        ["12/10", "13/10", "0/0", "1/1"],
        ["kernel 3x3/2", "kernel 5x5/2"],
        ["150%", "200%", "250%"],
        ["2026-01-01", "2026-01-02", "10:30:01", "3-4/10"],
    ],
)
def test_lookalikes_are_ignored(lines):
    assert run(*lines) == {}


def test_plain_counts_need_to_rise_first():
    assert run("intro tamam 4/10") == {}
    assert run("intro tamam 4/10", "intro tamam 4/10") == {}
    assert run("intro tamam 4/10", "outro tamam 5/10") == {"": (5, 10)}


def test_evidence_keeps_its_original_time():
    detector = Detector()
    assert detector.feed("intro 1/10", 100.0) == []
    assert [(at, p.done) for at, p in detector.feed("outro 2/10", 190.0)] == [(100.0, 1), (190.0, 2)]


def test_changing_descriptions_stay_one_bar():
    assert run(*[f"file {i}.wav:  {i}0%|#| {i}/10 [00:0{i}<00:09, 1it/s]" for i in range(10)]) == {"": (9, 10)}


def test_out_of_order_workers_never_move_backwards():
    detector = Detector()
    done = [p.done for n in (4, 6, 5, 7) for _, p in detector.feed(f"[{n}/40] x", 0)]
    assert done == [4, 6, 7]


def test_a_second_bar_of_the_same_size_restarts():
    assert run("[39/40] a", "[40/40] a", "[1/40] b") == {"": (1, 40)}


def test_bars_of_different_sizes_are_separate():
    assert run("[3/3] load", "[1/29] render") == {"": (3, 3), "of 29": (1, 29)}


def test_message_is_the_rest_of_the_line():
    assert Detector().feed("[3/10] ses_03.wav", 0) == [(0, Progress(3, 10, message="ses_03.wav"))]


def test_message_has_no_leftovers():
    line = "Receiving objects: 100% (22/22), 20.74 KiB | 1.15 MiB/s, done."
    assert Detector().feed("Receiving objects:  95% (21/22), 20 KiB", 0) == []
    detector = Detector()
    detector.feed("Receiving objects:  95% (21/22), 20 KiB", 0)
    assert detector.feed(line, 1)[-1][1].message == "Receiving objects:, 20.74 KiB | 1.15 MiB/s, done"


def test_hostile_and_noisy_output_stays_fast():
    lines = ["a" * 100_000, "%" * 50_000, "1/" * 50_000, ": " * 50_000, "[" * 50_000, "=" * 50_000, "1" * 50_000]
    lines += [f"INFO loaded sample {i} from disk in 0.{i} ms (cache 5/{i})" for i in range(20_000)]
    detector, started = Detector(), time.perf_counter()
    for line in lines:
        detector.feed(line, 0)
    assert time.perf_counter() - started < 3
