"""Terminal rendering. Reads the records only; closing it never touches the job."""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass

from rich import box
from rich.console import Console, Group, RenderableType
from rich.padding import Padding
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from etarange import platform_
from etarange.estimator import Estimate, Timeline, estimate, rounded
from etarange.evaluate import TARGET, Report
from etarange.launcher import reconcile, take_window
from etarange.platform_ import console_encoding
from etarange.progress import last_visible_line
from etarange.store import DONE, ERROR, RUNNING, STALLED, STARTING, STOPPED, USER, WAITING, Job, Pause, Step, Store
from etarange.text import format_duration

FPS = 10
READ_EVERY = 0.4
MAX_BARS = 3
MAX_EARLIER = 4
MAX_ENDED = 5
_TAIL_BYTES = 8192

# Only glyphs that legacy console fonts have.
_WAVE = "░▒▓█▓▒"
_SPINNER = "|/-\\"
_MOVING = (STARTING, RUNNING)
_COLORS = {
    STARTING: "cyan", RUNNING: "cyan", WAITING: "yellow", STALLED: "magenta", DONE: "green", ERROR: "red", STOPPED: "white",
}  # fmt: skip
_LABELS = {WAITING: "waiting for you", STALLED: "may be stuck"}


def format_range(low: float, high: float) -> str:
    """'14-23 min', '40-50 s', '1h 50m - 2h 20m'."""
    first, last = rounded(low, high)
    if last >= 3600:
        return f"{format_duration(first)} - {format_duration(last)}" if first else f"under {format_duration(last)}"
    unit, name = (1, "s") if last < 120 else (60, "min")
    return f"{first // unit}-{last // unit} {name}" if first else f"under {last // unit} {name}"


def format_clock(low: float, high: float, now: float) -> str:
    """'ends 15:02-15:11', from the same rounded range. Empty when the clock adds nothing."""
    first, last = rounded(low, high)
    if last < 120:
        return ""
    today = time.localtime(now)[:3]
    begin, end = time.localtime(now + first), time.localtime(now + last)
    if end[:3] == today:
        return f"ends {time.strftime('%H:%M', begin)}-{time.strftime('%H:%M', end)}"
    return f"ends {time.strftime('%d.%m. %H:%M', begin)} - {time.strftime('%d.%m. %H:%M', end)}"


def format_left(guess: Estimate | None, steps: list[Step], now: float | None = None) -> str:
    """The remaining time, or why there is none. Empty when nothing is known at all."""
    if guess:
        scope = "" if guess.whole_job else " for this step"
        source = f"  (with {guess.runs} earlier run{'s' * (guess.runs > 1)})" if guess.runs else ""
        # The clock only for a running job: while it waits for the user, the end keeps moving.
        clock = format_clock(guess.low, guess.high, now) if now and guess.whole_job else ""
        return format_range(guess.low, guess.high) + scope + (f"  {clock}" if clock else "") + source
    unfinished = [step for step in steps if step.total and step.done < step.total]
    if not unfinished:
        return ""
    return "too early to estimate" if unfinished[-1].done < 5 else "too uncertain to estimate"


def elapsed(job: Job, now: float) -> float:
    return (job.ended_at or now) - (job.started_at or job.created_at)


def progress_bar(done: int, total: int | None, width: int, frame: int, status: str) -> Text:
    """One block per item when they fit, otherwise a continuous bar. Moves while running."""
    moving = status in _MOVING
    color = _COLORS[status]
    bar = Text()
    if total is None:
        if not moving:
            return Text("─" * width, style=color)
        size = max(3, width // 6)
        span = width - size
        position = span - abs(frame % (2 * span) - span) if span else 0
        bar.append("░" * position, "bright_black")
        bar.append("█" * size, color)
        bar.append("░" * (width - size - position), "bright_black")
        return bar

    cell = (width - (total - 1)) // total
    if cell >= 2:
        for index in range(total):
            if index:
                bar.append(" ")
            if index < done:
                bar.append("█" * cell, "green")
            elif index == done and moving:
                bar.append("".join(_WAVE[(i - frame) % len(_WAVE)] for i in range(cell)), color)
            elif index == done and status in (ERROR, WAITING, STALLED, STOPPED):
                bar.append("▒" * cell, color)
            else:
                bar.append("░" * cell, "bright_black")
        return bar

    filled = width * done // total
    glint = frame % (width + 8)
    for index in range(width):
        if index < filled:
            bar.append("█", "bright_white" if moving and abs(index - glint) <= 1 else "green")
        elif index == filled and moving:
            bar.append(_WAVE[frame % len(_WAVE)], color)
        else:
            bar.append("░", "bright_black")
    return bar


def format_count(step: Step) -> str:
    if step.total is None:
        return f"{step.done} done"
    percent = f"{100 * step.done // step.total}%"
    return percent if step.percent else f"{step.done}/{step.total}  {percent}"


def _title(step: Step) -> str:
    """Guessed names such as "of 313" only repeat the count, so they are not worth a line."""
    return "" if re.fullmatch(r"of (\d+|unknown)( \(\w+\))?", step.name) else step.name


def _step_rows(step: Step, status: str, current: bool, width: int, frame: int) -> list[Text]:
    rows = [Text()]
    if title := _title(step):
        rows.append(Text(title, "bold" if current else "", no_wrap=True, overflow="ellipsis"))
    rows.append(progress_bar(step.done, step.total, width, frame, status))
    line = Text(format_count(step), style="bold", no_wrap=True, overflow="ellipsis")
    if step.message:
        line.append(f"  {step.message}", "not bold")
    return [*rows, line]


def render(
    job: Job, steps: list[Step], pauses: list[Pause], last_line: str, now: float, frame: int, width: int, left: str = ""
) -> Panel:
    color = _COLORS[job.status]
    spinner = f"{_SPINNER[frame // 2 % len(_SPINNER)]} " if job.status in _MOVING else ""
    header = Table.grid(expand=True)
    header.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    header.add_column(justify="right", no_wrap=True)
    state = Text(f"{spinner}{_LABELS.get(job.status, job.status)}", style=f"bold {color}")
    if job.exit_code:
        state.append(f" (exit code {job.exit_code})")
    header.add_row(Text(job.name, style="bold"), state)
    rows: list = [header]
    if job.status == WAITING and pauses:
        # Blink between two styles: this is the one state that needs a person.
        style = f"bold {color}" if frame // 5 % 2 else f"bold reverse {color}"
        rows += [Text(), Text(f" {pauses[-1].reason or 'the job needs your input'} ", style)]

    bar_width = max(10, min(width - 6, 100))
    if not steps and job.active:
        rows += [Text(), progress_bar(0, None, bar_width, frame, job.status), Text("no progress reported yet", "dim")]
    shown = steps[-MAX_BARS:]
    if hidden := steps[: len(steps) - len(shown)]:
        rows.append(Text())
        if len(hidden) > MAX_EARLIER:
            rows.append(Text(f"{len(hidden) - MAX_EARLIER} earlier steps", "dim"))
        for step in hidden[-MAX_EARLIER:]:
            style = "green" if step.done == step.total else "dim"
            rows.append(Text(f"{format_count(step)}  {_title(step) or step.message}", style, no_wrap=True, overflow="ellipsis"))
    for step in shown:
        finished = step.done == step.total and step is not shown[-1]
        rows += _step_rows(step, DONE if finished else job.status, step is shown[-1], bar_width, frame)
    if shown and job.status == RUNNING and shown[-1].done == shown[-1].total and now - shown[-1].updated_at > 3:
        # A full bar often is just the preparation; do not look finished while work goes on.
        rows += [Text(), progress_bar(0, None, bar_width, frame, RUNNING)]
        rows.append(Text("still working, no further progress reported", "dim"))

    timing = f"elapsed  {format_duration(elapsed(job, now))}"
    waited = sum((pause.ended_at or now) - pause.started_at for pause in pauses if pause.kind == USER)
    if waited >= 1:
        timing += f"  (waited for you {format_duration(waited)})"
    rows += [Text(), Text(timing)]
    if job.status == STALLED:
        quiet = now - max(job.last_sign_at or 0, *(step.updated_at for step in steps), job.started_at or now)
        rows.append(Text(f"no sign of life for {format_duration(quiet)}; end it with: etarange stop {job.id}", color))
    if left and job.active:
        rows.append(Text.assemble("left     ", (left, "dim" if left.startswith("too") else "bold")))
    if job.note:
        rows.append(Text(job.note, "red"))
    if last_line:
        rows.append(Text(f"last log {last_line}", "dim", no_wrap=True, overflow="ellipsis"))
    return Panel(Group(*rows), box.SQUARE, title=f"etarange #{job.id}", border_style=color, padding=(0, 1))


def window_title(job: Job, steps: list[Step]) -> str:
    """Readable from the taskbar: '45% video', 'waiting for you: video'."""
    if job.status != RUNNING:
        return f"{_LABELS.get(job.status, job.status)}: {job.name}"
    step = steps[-1] if steps else None
    return f"{100 * step.done // step.total}% {job.name}" if step and step.total else job.name


def read_last_line(path: str) -> str:
    try:
        with open(path, "rb") as log:
            log.seek(max(0, os.path.getsize(path) - _TAIL_BYTES))
            return last_visible_line(log.read(), console_encoding())
    except OSError:
        return ""


class Painter:
    """Redraws a panel in place, on the terminal's alternate screen.

    rich.Live erases the old frame before drawing the next, which visibly flickers in
    the classic Windows console. Lines are padded to the full width, so writing over
    them is enough. On the normal screen, making the window narrower would wrap
    the old lines and leave debris; the alternate screen is never wrapped.
    """

    def __init__(self, console: Console) -> None:
        self._console = console
        self._drawn: tuple[int, int, int] | None = None  # width, height, lines

    def __enter__(self) -> Painter:
        self._write("\x1b[?1049h\x1b[?25l\x1b[?7l")  # alternate screen, no cursor, no line wrapping
        return self

    def __exit__(self, *_: object) -> None:
        self._write("\x1b[?7h\x1b[?25h\x1b[?1049l")

    def _write(self, text: str) -> None:
        self._console.file.write(text)
        self._console.file.flush()

    def paint(self, content: RenderableType) -> None:
        width, height = self._console.size
        with self._console.capture() as capture:
            self._console.print(Padding(content, 0))  # pads every line
        lines = capture.get().rstrip("\n").split("\n")[:height]
        drawn = (width, height, len(lines))
        # Clear only when something could be left over, to avoid flicker.
        stale = self._drawn is None or drawn[:2] != self._drawn[:2] or drawn[2] < self._drawn[2]
        self._write("\x1b[H" + ("\x1b[2J" if stale else "") + "\r\n".join(lines))
        self._drawn = drawn


@dataclass(frozen=True)
class View:
    """What the screen needs to know about one job."""

    job: Job
    steps: list[Step]
    pauses: list[Pause]
    last_line: str
    left: str

    def panel(self, now: float, frame: int, width: int) -> Panel:
        return render(self.job, self.steps, self.pauses, self.last_line, now, frame, width, self.left)


class Reader:
    def __init__(self, store: Store) -> None:
        self._store = store
        self._histories: dict[int, list[Timeline]] = {}

    def read(self, job: Job) -> View:
        store, job = self._store, reconcile(self._store, job)
        steps, left = store.steps(job.id), ""
        if job.active:
            if job.id not in self._histories:
                self._histories[job.id] = store.history(job)
            now = time.time()
            guess = estimate(store.timeline(job, now), self._histories[job.id])
            left = format_left(guess, steps, now if job.status == RUNNING else None)
        else:
            self._histories.pop(job.id, None)
        return View(job, steps, store.pauses(job.id), read_last_line(job.log_path), left)


def _can_animate(console: Console) -> bool:
    return console.is_terminal and not console.legacy_windows


def watch(store: Store, job: Job, console: Console) -> None:
    """Follow one job until it ends. Without a terminal, print one snapshot."""
    reader = Reader(store)
    view, frame, title = reader.read(job), 0, ""
    if _can_animate(console):
        with Painter(console) as painter:
            next_read = 0.0
            while True:
                if time.monotonic() >= next_read:
                    view = reader.read(store.job(job.id))
                    next_read = time.monotonic() + READ_EVERY
                    if (newest := window_title(view.job, view.steps)) != title:
                        title = newest
                        console.set_window_title(title)
                painter.paint(view.panel(time.time(), frame, console.width))
                if not view.job.active:
                    break
                frame += 1
                time.sleep(1 / FPS)
    console.print(view.panel(time.time(), 0, console.width))  # stays in the terminal's history


def _small_panel(view: View, frame: int, width: int) -> Panel:
    """Name, bar and remaining time only, for when several jobs share a small window."""
    job, step = view.job, view.steps[-1] if view.steps else None
    color = _COLORS[job.status]
    header = Table.grid(expand=True)
    header.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    header.add_column(justify="right", no_wrap=True)
    header.add_row(Text(job.name, "bold"), Text(_LABELS.get(job.status, job.status), f"bold {color}"))
    done, total = (step.done, step.total) if step else (0, None)
    line = Text(format_count(step) if step else "no progress reported yet", no_wrap=True, overflow="ellipsis")
    if job.status == WAITING and view.pauses and view.pauses[-1].reason:
        line = Text(view.pauses[-1].reason, f"bold {color}", no_wrap=True, overflow="ellipsis")
    elif view.left:
        line.append(f"  left {view.left}", "dim")
    bar = progress_bar(done, total, max(10, min(width - 6, 100)), frame, job.status)
    return Panel(Group(header, bar, line), box.SQUARE, title=f"etarange #{job.id}", border_style=color, padding=(0, 1))


def _ended_line(view: View, now: float) -> Text:
    job = view.job
    line = Text(no_wrap=True, overflow="ellipsis")
    line.append(f"  {job.status:<8}", _COLORS[job.status])
    line.append(f"{job.name}  ")
    line.append(f"{format_count(view.steps[-1])}  " if view.steps else "", "dim")
    return line.append(f"{format_duration(elapsed(job, now))}  #{job.id}", "dim")


def dashboard(views: list[View], console: Console, now: float, frame: int) -> Group:
    """All running jobs, or the latest result, and below it what ended before. Never higher than the window."""
    width, height = console.size
    active = sorted((v for v in views if v.job.active), key=lambda v: (v.job.status != WAITING, v.job.id))
    ended = sorted((v for v in views if not v.job.active), key=lambda v: v.job.ended_at, reverse=True)
    footer: list[RenderableType] = []
    if not active:
        active, ended = ended[:1], ended[1:]
        footer = [Text(), Text("The next job will show up here. Press Enter to close this window.", "dim")]

    def lines(*parts: RenderableType) -> int:
        return len(console.render_lines(Group(*parts))) if parts else 0

    room = height - lines(*footer)
    panels = [view.panel(now, frame, width) for view in active]
    if len(panels) > 1 and lines(*panels) > room:
        panels = [_small_panel(view, frame, width) for view in active]
        if lines(*panels) > room:
            while len(panels) > 1 and lines(*panels) > room - 1:
                panels.pop()
            panels.append(Text(f"  {len(active) - len(panels)} more running; see them with: etarange list", "yellow"))
    room -= lines(*panels) + 2  # an empty line and a heading
    if ended and room > 0:
        panels += [Text(), Text("  ended earlier", "dim"), *(_ended_line(view, now) for view in ended[:room])]
    return Group(*panels, *footer)


def dashboard_title(views: list[View]) -> str:
    active = [view for view in views if view.job.active]
    if not active:
        newest = max(views, key=lambda v: v.job.ended_at, default=None)
        return window_title(newest.job, newest.steps) if newest else "etarange"
    first = min(active, key=lambda v: (v.job.status != WAITING, v.job.id))
    return window_title(first.job, first.steps) + (f" (+{len(active) - 1} more)" if len(active) > 1 else "")


def shared_window(store: Store, first: Job, console: Console) -> None:
    """The one window that shows every job. It stays open for later jobs until Enter is pressed."""
    reader = Reader(store)

    def read() -> list[View]:
        return [reader.read(job) for job in store.window_jobs(first.created_at, MAX_ENDED + 1)]

    if not _can_animate(console):
        console.print(dashboard(read(), console, time.time(), 0))
        return
    if not take_window(store):
        return
    try:
        with Painter(console) as painter:
            views, frame, next_read, title = [], 0, 0.0, ""
            while True:
                if time.monotonic() >= next_read:
                    views = read()
                    next_read = time.monotonic() + READ_EVERY
                    if (newest := dashboard_title(views)) != title:
                        title = newest
                        console.set_window_title(title)
                painter.paint(dashboard(views, console, time.time(), frame))
                # Read the keys even while jobs run, so that an early Enter does not close the window later.
                if platform_.enter_pressed() and not any(view.job.active for view in views):
                    # A job may be starting right now, believing that this window will show it.
                    store.release_window(os.getpid())
                    if not any(job.active for job in store.window_jobs(first.created_at, 0)) or not take_window(store):
                        return
                frame += 1
                time.sleep(1 / FPS)
    finally:
        store.release_window(os.getpid())


def job_table(store: Store, jobs: list[Job], now: float) -> Table:
    table = Table(box=None, pad_edge=False, header_style="bold")
    for column in ("ID", "NAME", "STATUS", "PROGRESS", "ELAPSED", "LEFT"):
        table.add_column(column, no_wrap=column != "NAME")
    for job in jobs:
        steps = store.steps(job.id)
        progress = format_count(steps[-1]) if steps else "-"
        left = ""
        if job.active:
            left = format_left(estimate(store.timeline(job, now), store.history(job)), steps)
        status = Text(_LABELS.get(job.status, job.status), _COLORS[job.status])
        table.add_row(str(job.id), Text(job.name), status, progress, format_duration(elapsed(job, now)), left)
    return table


def eval_table(report: Report) -> Group:
    """Scores of the ranges, next to the usual elapsed / done * remaining."""
    table = Table(box=None, pad_edge=False, header_style="bold")
    table.add_column("")
    table.add_column("ETARANGE", justify="right")
    table.add_column("SIMPLE AVERAGE", justify="right")
    table.add_row("real end inside the range", f"{report.coverage:.0%}", "gives no range")
    table.add_row("  the same before rounding", f"{report.raw_coverage:.0%}", "")
    if report.compared:
        table.add_row("mean error, % of job time", f"{report.error_compared:.1%}", f"{report.simple_error:.1%}")
    table.add_row("mean range width, % of job time", f"{report.width:.0%}", "")
    table.add_row("typical range, high / low", f"{report.factor:.1f}x", "")
    table.add_row("moments with a range", f"{report.shown:.0%}", "")

    verdicts = []
    if report.coverage < TARGET - 0.05:
        verdicts.append(Text(f"Target missed: ranges should hold the real end about {TARGET:.0%} of the time.", "red"))
    elif report.coverage > TARGET + 0.15:
        verdicts.append(Text("Ranges are safer than intended; they could be narrower.", "yellow"))
    else:
        verdicts.append(Text(f"On target: about {TARGET:.0%} of real ends should fall inside.", "green"))
    if report.compared:
        better = report.error_compared < report.simple_error
        text = "More accurate than the simple average." if better else "NOT more accurate than the simple average."
        verdicts.append(Text(text, "green" if better else "red"))
    if report.jobs_with_range < 20:
        verdicts.append(Text(f"Only {report.jobs_with_range} jobs so far: treat these numbers as a rough hint.", "yellow"))
    return Group(table, Text(), *verdicts)
