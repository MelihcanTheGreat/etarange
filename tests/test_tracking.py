"""End-to-end progress capture and the waiting state."""

import io
import sqlite3
import sys

import pytest
from rich.console import Console

from conftest import FAKE_AUDIO
from etarange import store as store_module, ui
from etarange.progress import Progress, Waiting, parse_line
from etarange.store import AUTO, DONE, RUNNING, WAITING, Store


@pytest.mark.parametrize("style, expected", [("count", 5), ("tqdm", 5), ("percent", 100)])
def test_ordinary_output_is_tracked(cli, style, expected):
    if style == "tqdm":
        pytest.importorskip("tqdm")
    cli("run", "--no-window", "--", sys.executable, FAKE_AUDIO, 5, 0.4, "--style", style)
    assert cli.wait_end().status == DONE
    (step,) = cli.steps()
    assert (step.name, step.done, step.total) == ("", expected, expected)
    # Look at when each value was recorded; polling from here misses some on a busy machine.
    store = Store(cli.root)
    (track,) = store.timeline(store.job(1), 0).tracks
    store.close()
    assert len({point.at for point in track.points}) >= 4, "progress must arrive while the job runs"


def test_slow_tqdm_is_not_one_update_behind(cli):
    pytest.importorskip("tqdm")
    cli("run", "--no-window", "--", sys.executable, FAKE_AUDIO, 2, 2.5, "--style", "tqdm")
    cli.wait(lambda: cli.steps() and cli.steps()[0].done == 1)
    assert cli.job().status == RUNNING
    assert cli.wait_end().status == DONE


def test_unknown_total_has_no_percentage(cli):
    cli("run", "--no-window", "--", sys.executable, FAKE_AUDIO, 3, 0.05, "--style", "unknown")
    cli.wait_end()
    assert (cli.steps()[0].done, cli.steps()[0].total) == (3, None)
    output = cli("watch", 1).stdout
    assert "3 done" in output and "%" not in output


def test_waiting_for_the_user_and_back(cli):
    args = [3, 0.3, "--ask-at", 2, "--ask-seconds", 5]  # long enough for a slow machine to start `watch`
    cli("run", "--no-window", "--", sys.executable, FAKE_AUDIO, *args)
    cli.wait(lambda: cli.job().status == WAITING)
    output = cli("watch", 1).stdout
    assert "waiting for you" in output and "Is ses_02.wav good enough" in output
    assert cli.wait_end().status == DONE
    store = Store(cli.root)
    (pause,) = store.pauses(1)
    store.close()
    assert 4.5 < pause.ended_at - pause.started_at < 7


def test_waiting_is_seen_right_after_an_open_tqdm_line(cli):
    pytest.importorskip("tqdm")
    args = [4, 0.4, "--style", "tqdm", "--ask-at", 3, "--ask-seconds", 2]
    cli("run", "--no-window", "--", sys.executable, FAKE_AUDIO, *args)
    cli.wait(lambda: cli.job().status == WAITING)
    assert cli.wait_end().status == DONE
    assert (cli.steps()[0].done, cli.steps()[0].total) == (4, 4), "the bar is still followed afterwards"


def test_a_full_bar_does_not_look_finished_while_working(tmp_path):
    store = Store(tmp_path)
    job = store.create_job("a", ".", "x")
    store.set_running(job.id, 1, None)
    store.record(job.id, Progress(313, 313, message="Loading weights"), AUTO)
    now = store.steps(job.id)[0].updated_at
    for later, expected in ((1, False), (10, True)):
        console = Console(file=io.StringIO(), width=80)
        console.print(ui.render(store.job(job.id), store.steps(job.id), [], "", now + later, 0, 80))
        assert ("still working" in console.file.getvalue()) == expected
    store.close()


def test_waiting_through_the_command_line(cli):
    cli("run", "--no-window", "--", sys.executable, "-c", "import time; time.sleep(8)")
    cli("update", "2/5", "--waiting", "Onaylıyor musun?", "--job", 1)
    assert (cli.job().status, cli.steps()[0].done) == (WAITING, 2)
    cli("update", "--resume", "--job", 1)
    assert cli.job().status == RUNNING
    cli("update", "--waiting", "again", "--job", 1)
    cli("update", "3/5", "--job", 1)
    assert cli.job().status == RUNNING, "new progress ends the waiting"
    assert "nothing to report" in cli("update", "--job", 1, check=False).stderr
    cli.wait_end()


def test_waiting_lines():
    assert parse_line("::etarange:: waiting") == Waiting(True)
    assert parse_line("::etarange:: waiting Devam?") == Waiting(True, "Devam?")
    assert parse_line("::etarange:: resumed") == Waiting(False)
    assert parse_line("waiting for lock") is None


def test_the_jobs_own_report_replaces_guesses(tmp_path):
    store = Store(tmp_path)
    job = store.create_job("a", ".", "x")
    store.record(job.id, Progress(3, 40), AUTO)
    store.record(job.id, Progress(1, 5, "Render"), "update")
    store.record(job.id, Progress(4, 40), AUTO)
    assert [(s.name, s.done) for s in store.steps(job.id)] == [("Render", 1)]
    store.close()


def test_stage_one_database_is_upgraded(tmp_path):
    db = sqlite3.connect(tmp_path / "etarange.db")
    db.executescript(store_module._MIGRATIONS[0] + "PRAGMA user_version = 1;")
    db.execute("INSERT INTO jobs (name, cwd, command, status, log_path, created_at) VALUES ('old','.','x','done','',1)")
    db.execute("INSERT INTO steps (job_id, name, done, total, message, started_at, updated_at) VALUES (1,'',5,5,'',1,2)")
    db.commit()
    db.close()
    for _ in range(2):
        store = Store(tmp_path)
        assert store.job(1).name == "old" and store.steps(1)[0].done == 5 and store.pauses(1) == []
        store.close()


def test_a_briefly_unavailable_database_is_tried_again(tmp_path, monkeypatch):
    real, calls = sqlite3.connect, []

    class Refusing:
        row_factory = None

        def execute(self, *_):
            raise sqlite3.OperationalError("disk I/O error")

        def close(self):
            pass

    def connect(*args, **kwargs):
        calls.append(1)
        return Refusing() if len(calls) < 3 else real(*args, **kwargs)

    monkeypatch.setattr(store_module.sqlite3, "connect", connect)
    store = Store(tmp_path)
    assert len(calls) == 3 and store.jobs() == []
    store.close()
