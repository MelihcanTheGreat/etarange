"""Background process that owns one job: starts it, follows its log, records the end."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import BinaryIO

from etarange import notify, platform_
from etarange.detect import Detector
from etarange.progress import LineSplitter, Progress, Waiting, parse_line
from etarange.stall import StallDetector
from etarange.store import AUTO, DONE, ERROR, STALLED, STOPPED, WAITING, Store
from etarange.text import format_duration

POLL_SECONDS = 0.25
SIGN_EVERY = 2.0
STOP_GRACE = 3.0
LEFTOVER_GRACE = 1.0
LEFTOVER_NOTE = "processes started by this job are still running; end them with: etarange stop {}"
READ_BYTES = 1 << 20
SLEEP_GAP = 30.0  # we wake up every poll, so a gap this long means the computer slept


def child_environment(job_id: int) -> dict[str, str]:
    env = dict(os.environ)
    env["ETARANGE_JOB_ID"] = str(job_id)
    # Only affects Python programs: report progress immediately, and in UTF-8.
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


class Recorder:
    """Turns output lines into records, keeping only the newest state per step and poll."""

    def __init__(self, store: Store, job_id: int) -> None:
        self._store, self._job_id = store, job_id
        self._detector: Detector | None = Detector()
        self._latest: dict[str, Progress] = {}

    def consume(self, lines: list[str]) -> None:
        now = time.time()
        fresh: dict[str, tuple[float, Progress]] = {}
        for line in lines:
            report = parse_line(line)
            if report is None:
                if self._detector:
                    for at, progress in self._detector.feed(line, now):
                        if at < now:  # evidence gathered earlier keeps its own time
                            self._save(progress, AUTO, at)
                        else:
                            fresh[progress.step] = (at, progress)
                continue
            if isinstance(report, Progress):
                if self._detector:
                    self._detector = None  # the job counts for itself, so stop guessing
                    fresh.clear()
                    self._latest.clear()
                fresh[report.step] = (now, report)
                continue
            self._flush(fresh)
            if report.active:
                self._store.set_waiting(self._job_id, report.reason)
            else:
                self._store.resume(self._job_id)
        self._flush(fresh)

    def _flush(self, fresh: dict[str, tuple[float, Progress]]) -> None:
        for at, progress in fresh.values():
            self._save(progress, AUTO if self._detector else "line", at)
        fresh.clear()

    def _save(self, progress: Progress, source: str, at: float) -> None:
        if self._latest.get(progress.step) != progress:
            self._store.record(self._job_id, progress, source, at)
            self._latest[progress.step] = progress


class Supervisor:
    """Looks after one running job until it and its leftovers are gone."""

    def __init__(self, store: Store, job_id: int, tree: platform_.ProcessTree, notify_user: bool) -> None:
        self._store, self._job_id, self._tree = store, job_id, tree
        self._notify = notify_user
        self._recorder = Recorder(store, job_id)
        self._splitter = LineSplitter(platform_.console_encoding())
        self._unfinished = ""
        self._stall = StallDetector(time.time())
        self._awake_at = self._saved_sign = time.time()
        self._reported_at = 0.0
        self._announced: float | None = None  # start of the pause the user was told about

    def follow(self, log_path: str) -> None:
        with open(log_path, "rb") as output:
            while True:
                try:
                    code = self._tree.root.wait(POLL_SECONDS)
                except subprocess.TimeoutExpired:
                    code = None
                self._check_sleep()
                self._read(output, code is not None)
                if code is not None:
                    self._end(DONE if code == 0 else ERROR, code)
                    return
                if self._store.job(self._job_id).stop_requested:
                    platform_.stop_tree(self._tree, STOP_GRACE)
                    self._tree.root.wait()
                    self._read(output, True)
                    self._end(STOPPED, None)
                    return
                self._check_state()

    def _check_sleep(self) -> None:
        now = time.time()
        if now - self._awake_at > SLEEP_GAP:
            self._store.add_sleep(self._job_id, self._awake_at, now)
            self._stall.restart_clock(now)
        self._awake_at = now

    def _read(self, output: BinaryIO, last: bool) -> None:
        quiet = True
        while chunk := output.read(READ_BYTES):
            quiet = False
            self._recorder.consume(self._splitter.feed(chunk))
        if last:
            self._recorder.consume(self._splitter.flush())
        elif quiet and self._unfinished:
            # Trust an unfinished line only after it stayed the same for a whole poll.
            self._recorder.consume([self._unfinished])
            self._unfinished = ""
        elif not quiet:
            self._unfinished = self._splitter.peek()
        if not quiet:
            self._sign_of_life()

    def _sign_of_life(self) -> None:
        now = time.time()
        self._stall.sign(now)
        if now - self._saved_sign >= SIGN_EVERY:
            self._store.set_last_sign(self._job_id, now)
            self._saved_sign = now

    def _check_state(self) -> None:
        now = time.time()
        reported_at = self._store.last_report_at(self._job_id)  # may come from `etarange update`
        if reported_at != self._reported_at:
            self._reported_at = reported_at
            self._sign_of_life()
        job = self._store.job(self._job_id)
        if job.status == WAITING:
            self._stall.restart_clock(now)
            pause = self._store.pauses(self._job_id)[-1]
            if pause.started_at != self._announced:
                self._announced = pause.started_at
                self._tell(notify.waiting_text(job, pause.reason))
            return
        stalled = self._stall.stalled(now, self._tree.cpu_seconds())
        if stalled != (job.status == STALLED):
            self._store.set_stalled(self._job_id, stalled)

    def _end(self, status: str, code: int | None) -> None:
        self._store.finish(self._job_id, status, code)
        job = self._store.job(self._job_id)
        duration = format_duration(job.ended_at - job.started_at)
        self._tell(notify.ended_text(job, self._store.steps(self._job_id), duration))
        self._mind_leftovers()

    def _mind_leftovers(self) -> None:
        """The command is over but may have left processes behind. Stay, so `stop` can end them."""
        time.sleep(LEFTOVER_GRACE if self._tree.alive() else 0)
        noted = False
        while self._tree.alive():
            if self._store.job(self._job_id).stop_requested:
                platform_.stop_tree(self._tree, STOP_GRACE)
                break
            if not noted:
                self._store.set_note(self._job_id, LEFTOVER_NOTE.format(self._job_id))
                noted = True
            time.sleep(1)
        if noted:
            self._store.set_note(self._job_id, "")

    def _tell(self, text: tuple[str, str] | None) -> None:
        if self._notify:
            notify.send(text)


def supervise(store: Store, job_id: int, argv: list[str], cwd: str, notify_user: bool = False) -> None:
    pid = os.getpid()
    store.set_supervisor(job_id, pid, platform_.process_start_token(pid), platform_.dies_with_session())
    log_path = store.job(job_id).log_path
    # The job writes straight to the file, so it survives even if this process dies.
    with open(log_path, "ab") as log:
        try:
            tree = platform_.ProcessTree(
                argv, cwd=cwd, env=child_environment(job_id), stdin=subprocess.DEVNULL, stdout=log, stderr=log
            )
        except (OSError, ValueError) as error:
            store.finish(job_id, ERROR, None, f"could not start: {error}")
            return
    store.set_running(job_id, tree.root.pid, platform_.process_start_token(tree.root.pid))
    Supervisor(store, job_id, tree, notify_user).follow(log_path)


def main() -> None:
    root, job_id = Path(sys.argv[1]), int(sys.argv[2])
    request = json.loads(sys.stdin.buffer.read())
    store = Store(root)
    try:
        supervise(store, job_id, request["argv"], request["cwd"], request["notify"])
    except Exception as error:
        store.finish(job_id, ERROR, None, f"supervisor failed: {error!r}")
        raise


if __name__ == "__main__":
    main()
