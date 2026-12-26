"""Terminal rendering. Reads the records only; closing it never touches the job."""

from __future__ import annotations

import os
import time

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from etarange.launcher import reconcile
from etarange.platform_ import console_encoding
from etarange.progress import last_visible_line
from etarange.store import DONE, ERROR, RUNNING, STARTING, Job, Step, Store

FPS = 10
READ_EVERY = 0.4
_TAIL_BYTES = 8192

# Only glyphs that legacy console fonts have.
_WAVE = "░▒▓█▓▒"
_SPINNER = "|/-\\"
_COLORS = {STARTING: "yellow", RUNNING: "cyan", DONE: "green", ERROR: "red"}


def format_duration(seconds: float) -> str:
    minutes, secs = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"


def elapsed(job: Job, now: float) -> float:
    return (job.ended_at or now) - (job.started_at or job.created_at)


def progress_bar(done: int, total: int | None, width: int, frame: int, status: str) -> Text:
    """One block per item when they fit, otherwise a continuous bar. Moves while running."""
    moving = status in (STARTING, RUNNING)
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
            elif index == done and status == ERROR:
                bar.append("▒" * cell, "red")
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


def render(job: Job, steps: list[Step], last_line: str, now: float, frame: int, width: int) -> Panel:
    color = _COLORS[job.status]
    spinner = f"{_SPINNER[frame // 2 % len(_SPINNER)]} " if job.active else ""
    header = Table.grid(expand=True)
    header.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    header.add_column(justify="right", no_wrap=True)
    state = Text(f"{spinner}{job.status}", style=f"bold {color}")
    if job.exit_code:
        state.append(f" (exit code {job.exit_code})")
    header.add_row(Text(job.name, style="bold"), state)
    rows: list = [header]

    bar_width = max(10, min(width - 6, 100))
    if not steps and job.active:
        rows += [Text(), progress_bar(0, None, bar_width, frame, job.status), Text("no progress reported yet", "dim")]
    for index, step in enumerate(steps):
        current = index == len(steps) - 1
        status = job.status if current or step.done != step.total else DONE
        rows.append(Text())
        if step.name:
            rows.append(Text(step.name, "bold" if current else "dim", no_wrap=True, overflow="ellipsis"))
        rows.append(progress_bar(step.done, step.total, bar_width, frame, status if current else DONE))
        count = f"{step.done}/{step.total}  {100 * step.done // step.total}%" if step.total else f"{step.done} done"
        line = Text(count, style="bold", no_wrap=True, overflow="ellipsis")
        if step.message:
            line.append(f"  {step.message}", "not bold")
        rows.append(line)

    rows += [Text(), Text(f"elapsed  {format_duration(elapsed(job, now))}")]
    if job.note:
        rows.append(Text(job.note, "red"))
    if last_line:
        rows.append(Text(f"last log {last_line}", "dim", no_wrap=True, overflow="ellipsis"))
    return Panel(Group(*rows), title=f"etarange #{job.id}", border_style=color, padding=(0, 1))


def read_last_line(path: str) -> str:
    try:
        with open(path, "rb") as log:
            log.seek(max(0, os.path.getsize(path) - _TAIL_BYTES))
            return last_visible_line(log.read(), console_encoding())
    except OSError:
        return ""


def watch(store: Store, job: Job, console: Console) -> Job:
    """Follow a job until it ends. Without a terminal, print one snapshot."""

    def frame_at(frame: int) -> Panel:
        return render(job, steps, last_line, time.time(), frame, console.width)

    job, steps, last_line = reconcile(store, job), store.steps(job.id), read_last_line(job.log_path)
    if not console.is_terminal:
        console.print(frame_at(0))
        return job
    console.set_window_title(f"etarange - {job.name}")
    with Live(frame_at(0), console=console, auto_refresh=False) as live:
        frame, next_read = 0, 0.0
        while True:
            if time.monotonic() >= next_read:
                job = reconcile(store, store.job(job.id))
                steps, last_line = store.steps(job.id), read_last_line(job.log_path)
                next_read = time.monotonic() + READ_EVERY
            live.update(frame_at(frame), refresh=True)
            if not job.active:
                return job
            frame += 1
            time.sleep(1 / FPS)


def job_table(store: Store, jobs: list[Job], now: float) -> Table:
    table = Table(box=None, pad_edge=False, header_style="bold")
    for column in ("ID", "NAME", "STATUS", "PROGRESS", "ELAPSED"):
        table.add_column(column, no_wrap=column != "NAME")
    for job in jobs:
        steps = store.steps(job.id)
        progress = "-"
        if steps:
            step = steps[-1]
            progress = f"{step.done}/{step.total}" if step.total else str(step.done)
        table.add_row(
            str(job.id), Text(job.name), Text(job.status, _COLORS[job.status]), progress, format_duration(elapsed(job, now))
        )
    return table
