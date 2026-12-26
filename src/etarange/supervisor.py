"""Background process that owns one job: starts it, follows its log, records the end."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from etarange import platform_
from etarange.detect import Detector
from etarange.progress import LineSplitter, Progress, Waiting, parse_line
from etarange.store import AUTO, DONE, ERROR, Store

POLL_SECONDS = 0.25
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


def supervise(store: Store, job_id: int, argv: list[str], cwd: str) -> None:
    pid = os.getpid()
    store.set_supervisor(job_id, pid, platform_.process_start_token(pid), platform_.dies_with_session())
    log_path = store.job(job_id).log_path
    # The job writes straight to the file, so it survives even if this process dies.
    with open(log_path, "ab") as log:
        try:
            child = subprocess.Popen(
                argv, cwd=cwd, env=child_environment(job_id), stdin=subprocess.DEVNULL, stdout=log, stderr=log
            )
        except (OSError, ValueError) as error:
            store.finish(job_id, ERROR, None, f"could not start: {error}")
            return
    store.set_running(job_id, child.pid, platform_.process_start_token(child.pid))

    splitter = LineSplitter(platform_.console_encoding())
    recorder = Recorder(store, job_id)
    unfinished = ""
    awake_at = time.time()
    with open(log_path, "rb") as output:
        while True:
            try:
                code = child.wait(POLL_SECONDS)
            except subprocess.TimeoutExpired:
                code = None
            if time.time() - awake_at > SLEEP_GAP:
                store.add_sleep(job_id, awake_at, time.time())
            awake_at = time.time()
            quiet = True
            while chunk := output.read(READ_BYTES):
                quiet = False
                recorder.consume(splitter.feed(chunk))
            if code is not None:
                recorder.consume(splitter.flush())
                break
            # Trust an unfinished line only after it stayed the same for a whole poll.
            if quiet and unfinished:
                recorder.consume([unfinished])
                unfinished = ""
            elif not quiet:
                unfinished = splitter.peek()
    store.finish(job_id, DONE if code == 0 else ERROR, code)


def main() -> None:
    root, job_id = Path(sys.argv[1]), int(sys.argv[2])
    request = json.loads(sys.stdin.buffer.read())
    store = Store(root)
    try:
        supervise(store, job_id, request["argv"], request["cwd"])
    except Exception as error:
        store.finish(job_id, ERROR, None, f"supervisor failed: {error!r}")
        raise


if __name__ == "__main__":
    main()
