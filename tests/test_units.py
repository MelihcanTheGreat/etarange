import io

import pytest
from rich.console import Console
from rich.panel import Panel

from etarange import platform_, ui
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


def test_painter_draws_over_the_old_frame_without_erasing():
    out = io.StringIO()
    console = Console(file=out, width=40, height=30, force_terminal=True, legacy_windows=False)
    painter = ui.Painter(console)
    painter.paint(Panel("one\ntwo"))
    for text, erases in (("three\nfour", False), ("short", True)):
        out.seek(0)
        out.truncate()
        painter.paint(Panel(text))
        assert out.getvalue().startswith("\x1b[3A\r")
        assert ("\x1b[J" in out.getvalue()) == erases
