"""Background process that owns one job: starts it, follows its log, records the end."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from etarange import platform_
from etarange.progress import LineSplitter, Progress, parse_line
from etarange.store import DONE, ERROR, Store

POLL_SECONDS = 0.25


def child_environment(job_id: int) -> dict[str, str]:
    env = dict(os.environ)
    env["ETARANGE_JOB_ID"] = str(job_id)
    # Only affects Python programs: report progress immediately, and in UTF-8.
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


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
    latest: dict[str, Progress] = {}

    def consume(lines: list[str]) -> None:
        fresh = {p.step: p for p in map(parse_line, lines) if p}
        for step, progress in fresh.items():
            if latest.get(step) != progress:
                store.record(job_id, progress, "line")
                latest[step] = progress

    with open(log_path, "rb") as output:
        while True:
            try:
                code = child.wait(POLL_SECONDS)
            except subprocess.TimeoutExpired:
                code = None
            consume(splitter.feed(output.read()))
            if code is not None:
                consume(splitter.flush())
                break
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
