import io
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from rich.console import Console
from rich.panel import Panel

from etarange import platform_, store as store_module, ui
from etarange.cli import default_name
from etarange.progress import LineSplitter, Progress, clean, last_visible_line, parse_count, parse_line
from etarange.redact import mask_command, mask_text
from etarange.store import DONE, ERROR, RUNNING, Store


@pytest.mark.parametrize(
    "line, expected",
    [
        ("::etarange:: 5/10", Progress(5, 10)),
        ("::etarange:: 5/10 işleniyor ses.wav", Progress(5, 10, message="işleniyor ses.wav")),
        ("::etarange:: [Convert audio] 5/10 a.wav", Progress(5, 10, "Convert audio", "a.wav")),
        ("::etarange:: 7", Progress(7)),
        ("::etarange:: 0/10", Progress(0, 10)),
        ("::etarange:: 11/10", None),
        ("::etarange:: 0/0", None),
        ("::etarange:: soon", None),
        ("::etarange:: 5/10abc", None),
        ("5/10", None),
        ("see ::etarange:: 5/10", None),
    ],
)
def test_parse_line(line, expected):
    assert parse_line(line) == expected


def test_parse_count_rejects_garbage():
    assert parse_count("5/10") == (5, 10)
    assert parse_count("5") == (5, None)
    assert all(parse_count(bad) is None for bad in ("", "-1/5", "a/b", "5/", "6/5", "1/2/3"))


def test_splitter_handles_carriage_returns_and_split_characters():
    splitter = LineSplitter()
    raw = "bir\rişlem\r\nson".encode()
    lines = [line for i in range(len(raw)) for line in splitter.feed(raw[i : i + 1])]
    assert lines + splitter.flush() == ["bir", "işlem", "son"]


def test_report_glued_to_an_open_line_is_split_off():
    assert LineSplitter().feed(b"50%|#| 5/10 [00:05]::etarange:: waiting ok?\n") == [
        "50%|#| 5/10 [00:05]", "::etarange:: waiting ok?",
    ]  # fmt: skip
    quoted = b"print('::etarange:: 5/10')\n"
    assert LineSplitter().feed(quoted) == [quoted.decode().strip()]


def test_non_utf8_output_uses_fallback():
    assert LineSplitter("cp857").feed("çığ\n".encode("cp857")) == ["çığ"]


def test_escape_sequences_are_removed():
    assert clean("\x1b[31mred\x1b[0m \x1b]0;title\x07ok\x07") == "red ok"


def test_last_visible_line_skips_reports_and_blanks():
    assert last_visible_line(b"hello\r\n::etarange:: 1/2\n\n") == "hello"
    assert last_visible_line(b"") == ""


@pytest.mark.parametrize(
    "text, secret",
    [
        ("--api-key=abc123", "abc123"),
        ("OPENAI_API_KEY=abc123", "abc123"),
        ("https://user:hunter2@host/x", "hunter2"),
        ("Authorization: Bearer abcdef123456", "abcdef123456"),
        ("run sk-" + "a1B2" * 8, "a1B2"),
        ("ghp_abcdefghijklmnopqrstuvwxyz0123", "ghp_abc"),
        ("bot 123456789:AAabcdefghijklmnopqrstuvwxyz0123456", "AAabcdef"),
        ('{"password": "two words"}', "two words"),
    ],
)
def test_mask_text(text, secret):
    assert secret not in mask_text(text)


def test_mask_command_hides_the_value_after_a_flag():
    assert mask_command(["x", "--token", "abc", "-n", "5"]) == ["x", "--token", "***", "-n", "5"]


def test_masking_leaves_normal_commands_alone():
    command = ["python", "train.py", "--epochs", "30", r"C:\Ses Dosyaları\a.wav", "https://example.com/a"]
    assert mask_command(command) == command


@pytest.mark.skipif(not platform_.IS_WINDOWS, reason="batch files are Windows only")
def test_batch_file_arguments_cannot_inject(tmp_path):
    batch = tmp_path / "tool.cmd"
    batch.write_text("@echo %*")
    assert platform_.resolve_command([str(batch), "plain arg"])[1:] == ["plain arg"]
    for bad in ("a&calc", "%PATH%", 'a"b', "a|b"):
        with pytest.raises(platform_.CommandError):
            platform_.resolve_command([str(batch), bad])


@pytest.mark.parametrize(
    "command, name",
    [
        (["python", "-u", r"work/render.py", "a.mp4"], "render"), (["py", "-m", "pytest", "-q"], "pytest"),
        (["ffmpeg", "-i", "a.py"], "ffmpeg"), (["python", "-c", "print(1)"], "python"), (["npm", "run", "x"], "npm"),
    ],
)  # fmt: skip
def test_default_name(command, name):
    assert default_name(command) == name


def test_first_recorded_end_wins(tmp_path):
    store = Store(tmp_path)
    job = store.create_job("a", ".", "x")
    store.finish(job.id, ERROR, 3)
    store.finish(job.id, DONE, 0)
    assert (store.job(job.id).status, store.job(job.id).exit_code) == (ERROR, 3)
    store.close()


@pytest.mark.parametrize("total", [1, 10, 29, 40, 5000, None])
@pytest.mark.parametrize("status", [RUNNING, DONE, ERROR])
def test_bar_never_exceeds_its_width(total, status):
    for frame in range(50):
        for done in (0, (total or 9) // 2, total or 9):
            assert len(ui.progress_bar(done, total, 60, frame, status)) <= 60


def test_bar_shows_five_of_ten_and_moves():
    bars = [ui.progress_bar(5, 10, 59, frame, RUNNING).plain.split(" ") for frame in range(4)]
    assert all(bar[:5] == ["█" * 5] * 5 and bar[6:] == ["░" * 5] * 4 for bar in bars)
    assert len({bar[5] for bar in bars}) > 1


def test_window_title_tells_the_state(tmp_path):
    store = Store(tmp_path)
    job = store.create_job("video", ".", "x")
    store.set_running(job.id, 1, None)
    store.record(job.id, Progress(9, 20), "line")
    assert ui.window_title(store.job(job.id), store.steps(job.id)) == "45% video"
    store.set_waiting(job.id, "ok?")
    assert ui.window_title(store.job(job.id), store.steps(job.id)) == "waiting for you: video"
    store.close()


def test_no_percentage_without_a_total(tmp_path):
    store = Store(tmp_path)
    job = store.create_job("a", ".", "x")
    store.record(job.id, Progress(7), "line")
    console = Console(file=io.StringIO(), width=80)
    console.print(ui.render(store.job(job.id), store.steps(job.id), [], "", 0, 0, 80))
    assert "7 done" in console.file.getvalue() and "%" not in console.file.getvalue()
    store.close()


def test_painter_erases_only_when_something_could_be_left_over():
    out = io.StringIO()
    console = Console(file=out, width=40, height=30, force_terminal=True, legacy_windows=False)
    painter = ui.Painter(console)

    def erases(text, **size):
        for name, value in size.items():
            setattr(console, name, value)
        out.seek(0)
        out.truncate()
        painter.paint(Panel(text))
        assert out.getvalue().startswith("\x1b[H")
        return "\x1b[2J" in out.getvalue()

    assert erases("one\ntwo")
    assert not erases("three\nfour"), "a normal redraw must not flicker"
    assert erases("short")
    assert erases("short", width=25), "resized"
    assert not erases("short")


@pytest.mark.parametrize("width", [20, 30, 45, 80, 200])
@pytest.mark.parametrize("status", [RUNNING, "waiting", "stalled", ERROR])
def test_every_line_fits_narrow_windows(tmp_path, width, status):
    store = Store(tmp_path)
    job = store.create_job("a rather long job name ğüşİı", ".", "x")
    store.set_running(job.id, 1, None)
    store.record(job.id, Progress(9, 200, "Encode everything", "a_very_long_file_name.wav"), "line")
    store.record(job.id, Progress(3, 10, "Upload", "part"), "line")
    if status == "waiting":
        store.set_waiting(job.id, "Is this storyboard good enough to continue with?")
    elif status == "stalled":
        store.set_stalled(job.id, True)
    elif status == ERROR:
        store.finish(job.id, ERROR, 1, "ended unexpectedly, exit code unknown")
    console = Console(file=io.StringIO(), width=width)
    left = "14-23 min  ends 15:02-15:11  (with 3 earlier runs)"
    args = (store.job(job.id), store.steps(job.id), store.pauses(job.id), "last " * 30, time.time(), 3, width, left)
    console.print(ui.render(*args))
    lines = console.file.getvalue().splitlines()
    assert {len(line) for line in lines} == {width}
    store.close()


def test_only_one_window_is_opened(tmp_path):
    store, alive = Store(tmp_path), {}

    def is_alive(pid, token):
        return alive.get(pid) == token

    def reserve(_):
        own = Store(tmp_path)
        try:
            return own.claim_window(is_alive)
        finally:
            own.close()

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(reserve, range(8))) == 1, "jobs started together open one window"
    alive[7] = "a"
    assert store.claim_window(is_alive, 7, "a"), "the window itself takes over"
    assert not store.claim_window(is_alive) and not store.claim_window(is_alive, 8, "b")
    store.release_window(8)
    assert not store.claim_window(is_alive), "only the owner can release it"
    alive.clear()
    assert store.claim_window(is_alive), "it was closed without a goodbye"
    store.release_window()
    assert store.claim_window(is_alive)
    store.close()


def test_a_window_that_never_appeared_is_not_waited_for(tmp_path, monkeypatch):
    store = Store(tmp_path)
    assert store.claim_window(platform_.is_same_process)
    later = time.time() + store_module.WINDOW_OPENS_WITHIN + 1
    monkeypatch.setattr(store_module.time, "time", lambda: later)
    assert store.claim_window(platform_.is_same_process)
    store.close()


def dashboard_of(store, since=0.0, width=80, height=30):
    console = Console(file=io.StringIO(), width=width, height=height, legacy_windows=False)
    reader = ui.Reader(store)
    views = [reader.read(job) for job in store.window_jobs(since, ui.MAX_ENDED + 1)]
    console.print(ui.dashboard(views, console, time.time(), 3))
    return console.file.getvalue(), ui.dashboard_title(views)


def test_the_window_shows_all_jobs(tmp_path):
    store = Store(tmp_path)
    jobs = [store.create_job(name, ".", "x") for name in ("old", "video", "audio")]
    for job in jobs:
        store.set_running(job.id, os.getpid(), platform_.process_start_token(os.getpid()))
        store.record(job.id, Progress(9, 20), "line")
    text, title = dashboard_of(store)
    assert all(name in text for name in ("old", "video", "audio"))
    assert "Press Enter" not in text and title == "45% old (+2 more)"

    store.finish(jobs[0].id, ERROR, 1)
    store.set_waiting(jobs[2].id, "ok?")
    text, title = dashboard_of(store)
    assert text.index("ok?") < text.index("video") < text.index("ended earlier") < text.index("old")
    assert title == "waiting for you: audio (+1 more)"

    store.finish(jobs[1].id, DONE, 0)
    store.finish(jobs[2].id, DONE, 0)
    text, title = dashboard_of(store)
    assert "Press Enter to close" in text and "next job will show up here" in text and title == "done: audio"
    assert "old" not in dashboard_of(store, since=store.job(jobs[1].id).ended_at)[0], "ended before the window opened"
    store.close()


@pytest.mark.parametrize("count", [0, 1, 2, 4, 12])
@pytest.mark.parametrize("width, height", [(80, 30), (120, 12), (40, 20)])
def test_the_window_is_never_overfull(tmp_path, count, width, height):
    store = Store(tmp_path)
    for number in range(count + 9):
        job = store.create_job(f"job {number:02d} with a rather long name", ".", "x")
        store.set_running(job.id, os.getpid(), platform_.process_start_token(os.getpid()))
        store.record(job.id, Progress(9, 20, "", "a_very_long_file_name.wav"), "line")
        if number < 9:
            store.finish(job.id, DONE, 0)
    text, _ = dashboard_of(store, width=width, height=height)
    lines = text.splitlines()
    assert len(lines) <= height and max(map(len, lines)) <= width
    if count == 12:
        assert "more running" in text
    store.close()
