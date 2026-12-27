"""Stopping, leftovers, stalls and notifications."""

import subprocess
import sys
from xml.etree import ElementTree

import pytest

from conftest import FAKE_AUDIO
from etarange import notify, platform_, stall, supervisor
from etarange.progress import Progress
from etarange.stall import StallDetector
from etarange.store import DONE, ERROR, RUNNING, STALLED, STOPPED, WAITING, Store

# Prints its own and its grandchild's pid, then both sleep.
FAMILY = (
    "import subprocess, sys, time, os\n"
    "p = subprocess.Popen([sys.executable, '-c', 'import os,time; print(os.getpid(), flush=True); time.sleep({child})'])\n"
    "print(os.getpid(), flush=True)\n"
    "time.sleep({parent})"
)


def family(cli, child, parent):
    cli("run", "--no-window", "--", sys.executable, "-c", FAMILY.format(child=child, parent=parent))
    lines = cli.wait(lambda: len(out := cli("logs", 1).stdout.split()) >= 2 and out)
    return [int(pid) for pid in lines]


def gone(pid):
    return platform_.process_start_token(pid) is None


def test_stop_ends_the_whole_tree_and_nothing_else(cli):
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        pids = family(cli, 60, 60)
        assert "job 1 stopped" in cli("stop", 1).stdout
        assert all(gone(pid) for pid in pids)
        assert bystander.poll() is None
    finally:
        bystander.kill()
    job = cli.job()
    assert (job.status, job.exit_code) == (STOPPED, None)
    assert gone(job.supervisor_pid)
    result = cli("stop", 1, check=False)
    assert result.returncode == 2 and "already ended (stopped)" in result.stderr


def test_stop_lets_the_job_clean_up(cli):
    code = (
        "import signal, sys, time\n"
        "def bye(*_): print('cleaned up', flush=True); sys.exit(0)\n"
        "signal.signal(getattr(signal, 'SIGBREAK', signal.SIGTERM), bye)\n"
        "print('ready', flush=True)\n"
        "while True: time.sleep(.05)"
    )
    cli("run", "--no-window", "--", sys.executable, "-c", code)
    cli.wait(lambda: "ready" in cli("logs", 1).stdout)
    cli("stop", 1)
    assert "cleaned up" in cli("logs", 1).stdout
    assert cli.job().status == STOPPED, "a stopped job is not a finished one"


def test_stop_ends_a_job_that_ignores_the_request(cli):
    code = "import signal, time\nsignal.signal(getattr(signal, 'SIGBREAK', signal.SIGTERM), signal.SIG_IGN)\nprint('ready', flush=True)\ntime.sleep(60)"
    cli("run", "--no-window", "--", sys.executable, "-c", code)
    cli.wait(lambda: "ready" in cli("logs", 1).stdout)
    cli("stop", 1)
    assert cli.job().status == STOPPED and gone(cli.job().child_pid)


def test_stop_ends_stubborn_descendants(cli, tmp_path):
    script = tmp_path / "stubborn.py"
    script.write_text(
        "import os, signal, subprocess, sys, time\n"
        "signal.signal(getattr(signal, 'SIGBREAK', signal.SIGTERM), signal.SIG_IGN)\n"
        "if len(sys.argv) == 1: subprocess.Popen([sys.executable, __file__, 'child'])\n"
        "print(os.getpid(), flush=True)\n"
        "time.sleep(60)"
    )
    cli("run", "--no-window", "--", sys.executable, script)
    pids = cli.wait(lambda: len(out := cli("logs", 1).stdout.split()) >= 2 and out)
    cli("stop", 1)
    assert all(gone(int(pid)) for pid in pids)


def test_stop_works_without_a_supervisor(cli):
    pids = family(cli, 60, 60)
    if platform_.IS_WINDOWS:
        subprocess.run(["taskkill", "/F", "/PID", str(cli.job().supervisor_pid)], check=True, capture_output=True)
    else:
        import os

        os.kill(cli.job().supervisor_pid, 9)
    assert "job 1 stopped" in cli("stop", 1).stdout
    cli.wait(lambda: all(gone(pid) for pid in pids))
    assert cli.job().status == STOPPED


def test_leftover_processes_are_reported_and_can_be_stopped(cli):
    pids = family(cli, 60, 2)
    job = cli.wait_end()
    assert job.status == DONE
    cli.wait(lambda: "still running" in cli.job().note)
    cli("stop", 1)
    assert all(gone(pid) for pid in pids)
    assert (cli.job().status, cli.job().note) == (DONE, "")


def test_no_supervisor_stays_behind(cli):
    cli("run", "--no-window", "--", sys.executable, "-c", "pass")
    job = cli.wait_end()
    cli.wait(lambda: gone(job.supervisor_pid), timeout=5)


# --- stalls ---


def play(signs, until, cpu=lambda t: 0.0):
    detector, now = StallDetector(0), 0
    signs = set(signs)
    while now < until:
        now += 1
        if now in signs:
            detector.sign(now)
        if detector.stalled(now, cpu(now) if cpu else None):
            return now
    return None


def test_silence_is_judged_by_the_jobs_own_rhythm():
    assert play(range(10, 101, 10), 1000) == 100 + stall.SHORTEST_LIMIT
    assert play(range(100, 1001, 100), 5000) == 1000 + 400
    assert play([], 5000) == stall.FIRST_LIMIT


def test_a_computing_job_gets_more_time():
    busy = play(range(10, 101, 10), 5000, cpu=lambda t: 0.9 * t)
    assert busy == 100 + stall.BUSY_FACTOR * stall.SHORTEST_LIMIT
    assert play([], 50_000, cpu=lambda t: 0.9 * t) is None, "silent by nature, but working"
    assert play(range(10, 101, 10), 5000, cpu=None) == 100 + 2 * stall.SHORTEST_LIMIT


def test_waiting_for_the_user_is_not_a_stall():
    detector = StallDetector(0)
    for now in (10, 20, 30, 40):
        detector.sign(now)
    detector.restart_clock(5000)
    assert not detector.stalled(5001, 0.0)


def test_a_stalled_job_is_shown_and_recovers(tmp_path, monkeypatch):
    monkeypatch.setattr(stall, "SHORTEST_LIMIT", 0.8)
    monkeypatch.setattr(stall, "SILENCE_FACTOR", 1.0)
    monkeypatch.setattr(stall, "CPU_WINDOW", 0.2)
    code = "import time\nfor pause in (.4,.4,.4,.4,.4,4,.6):\n  print('x', flush=True); time.sleep(pause)"
    store = Store(tmp_path)
    job = store.create_job("a", ".", "x")
    seen = []
    original = Store.set_stalled
    monkeypatch.setattr(Store, "set_stalled", lambda self, i, on: (seen.append(on), original(self, i, on)))
    supervisor.supervise(store, job.id, [sys.executable, "-c", code], str(tmp_path))
    assert seen == [True, False]
    assert store.job(job.id).status == DONE
    store.close()


def test_stalled_window(tmp_path, cli):
    cli("run", "--no-window", "--", sys.executable, "-c", "import time; print('x'); time.sleep(5)")
    store = Store(cli.root)
    store.record(1, Progress(3, 9), "update")
    store.set_stalled(1, True)
    output = cli("watch", 1).stdout
    assert "may be stuck" in output or cli.job().status == RUNNING, output
    store.close()
    cli.wait_end()


# --- notifications ---


@pytest.fixture
def told(monkeypatch):
    messages = []
    monkeypatch.setattr(platform_, "show_notification", lambda title, body: messages.append((title, body)))
    return messages


def supervise(tmp_path, *args, notify_user=True):
    store = Store(tmp_path)
    job = store.create_job("ses işi", ".", "x")
    supervisor.supervise(store, job.id, [sys.executable, str(FAKE_AUDIO), *map(str, args)], str(tmp_path), notify_user)
    store.close()


def test_user_is_told_once_about_waiting_and_the_end(tmp_path, told):
    supervise(tmp_path, 3, 0.1, "--ask-at", 2, "--ask-seconds", 1.5)
    assert told == [
        ("ses işi needs you", "Is ses_02.wav good enough to continue?"),
        ("ses işi is finished", told[-1][1]),
    ]
    assert told[-1][1].startswith("All 3 done in ")


def test_errors_are_announced_without_log_output(tmp_path, told):
    supervise(tmp_path, 3, 0.05, "--crash-at", 2)
    ((title, body),) = told
    assert title == "ses işi failed" and body.startswith("It stopped at 1 of 3 after") and "decode" not in body


def test_failing_at_the_very_end_is_worded_sensibly(tmp_path):
    store = Store(tmp_path)
    job = store.create_job("video", ".", "x")
    store.set_running(job.id, 1, None)
    store.record(job.id, Progress(9, 9), "line")
    store.finish(job.id, ERROR, 1)
    assert notify.ended_text(store.job(job.id), store.steps(job.id), "5s") == (
        "video failed", "It ended with an error after 5s.",
    )  # fmt: skip
    store.close()


def test_a_job_started_inside_a_job_is_not_called_doomed(cli):
    code = (
        "import subprocess, sys\n"
        "inner = [sys.executable, '-m', 'etarange', 'run', '--no-notify', '--no-window', '--', sys.executable, '-c', 'pass']\n"
        "print(subprocess.run(inner, capture_output=True, text=True).stderr or 'no warning')"
    )
    cli("run", "--no-window", "--", sys.executable, "-c", code)
    assert cli.wait_end().status == DONE and cli.wait_end(2).status == DONE
    # Being inside our own job must add no warning; one about the surrounding session is right.
    assert ("no warning" in cli("logs", 1).stdout) == (not platform_.dies_with_session())


def test_no_notify(tmp_path, told):
    supervise(tmp_path, 2, 0.05, notify_user=False)
    assert told == []


def test_stopping_is_not_announced():
    class Stopped:
        status = STOPPED

    assert notify.ended_text(Stopped, [], "1s") is None


@pytest.mark.skipif(not platform_.IS_WINDOWS, reason="Windows only")
def test_text_is_never_run_as_code(tmp_path, monkeypatch):
    """The real script with hostile text, writing the notification to a file instead of the screen."""
    marker, result = tmp_path / "pwned", tmp_path / "toast.xml"
    show = "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:ETARANGE_APP).Show($toast)"
    assert show in platform_._TOAST
    save = "[IO.File]::WriteAllText($env:ETARANGE_TEST_FILE, $xml.GetXml())"
    monkeypatch.setattr(platform_, "_TOAST", platform_._TOAST.replace(show, save))
    monkeypatch.setattr(platform_, "_register_app", lambda: None)
    monkeypatch.setenv("ETARANGE_TEST_FILE", str(result))
    started = []
    real = subprocess.Popen
    monkeypatch.setattr(platform_.subprocess, "Popen", lambda *a, **k: started.append(real(*a, **k)) or started[-1])
    title, body = f"$(New-Item '{marker}'); \"' & <x> ğüş", f"`n'; New-Item '{marker}' #"
    platform_.show_notification(title, body)
    started[0].wait(30)
    texts = [node.text for node in ElementTree.parse(result).iter("text")]
    assert texts == [title, body] and not marker.exists()


def test_statuses_are_distinct():
    assert len({DONE, ERROR, RUNNING, STALLED, STOPPED, WAITING}) == 6
