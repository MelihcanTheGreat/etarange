"""Start jobs through a detached supervisor and notice when one has vanished."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from etarange import platform_
from etarange.redact import mask_command, mask_text
from etarange.store import ERROR, STARTING, STOPPED, Job, Store

START_TIMEOUT = 20.0
STOP_TIMEOUT = 20.0


def module_args(*args: str) -> list[str]:
    # -P keeps files in the user's folder from shadowing our imports.
    return ["-P", "-m", *args]


def launch(store: Store, root: Path, name: str, argv: list[str], notify: bool = True) -> Job:
    argv = platform_.resolve_command(argv)
    cwd = os.getcwd()
    job = store.create_job(mask_text(name), cwd, subprocess.list2cmdline(mask_command(argv)))
    try:
        process = platform_.spawn_detached(module_args("etarange.supervisor", str(root), str(job.id)), cwd=root)
        # Sent over a pipe: the unmasked command never reaches the disk or our own command line.
        with process.stdin:
            process.stdin.write(json.dumps({"argv": argv, "cwd": cwd, "notify": notify}).encode("ascii"))
    except OSError as error:
        store.finish(job.id, ERROR, None, f"could not start the supervisor: {error}")
        return store.job(job.id)

    deadline = time.monotonic() + START_TIMEOUT
    while (job := store.job(job.id)).status == STARTING:
        exited = process.poll() is not None
        if exited or time.monotonic() > deadline:
            job = store.job(job.id)
            if job.status == STARTING and exited:
                store.finish(job.id, ERROR, None, f"the supervisor exited early (code {process.returncode})")
                job = store.job(job.id)
            break
        time.sleep(0.05)
    process.returncode = process.returncode or 0  # leaving it running is intended, no ResourceWarning
    return job


def show_window(store: Store, root: Path, job: Job) -> bool | None:
    """Open the shared window. None if one is open already, False if this system cannot."""
    if not store.claim_window(platform_.is_same_process):
        return None
    if platform_.open_window([sys.executable, *module_args("etarange", "watch", str(job.id), "--hold")], cwd=root):
        return True
    store.release_window()
    return False


def take_window(store: Store) -> bool:
    """Called by the window itself. False if another one was faster."""
    pid = os.getpid()
    return store.claim_window(platform_.is_same_process, pid, platform_.process_start_token(pid))


def reconcile(store: Store, job: Job) -> Job:
    """Mark a job as failed if its processes are gone but nobody recorded the end."""
    if not job.active:
        return job
    if job.supervisor_pid is None:
        if time.time() - job.created_at < START_TIMEOUT * 2:
            return job
    elif platform_.is_same_process(job.supervisor_pid, job.supervisor_token) or platform_.is_same_process(
        job.child_pid, job.child_token
    ):
        return job
    try:
        last_sign = os.path.getmtime(job.log_path)
    except OSError:
        last_sign = time.time()
    store.finish(job.id, ERROR, None, "ended unexpectedly, exit code unknown (shutdown or killed?)", at=last_sign)
    return store.job(job.id)


def stop(store: Store, job: Job) -> bool:
    """End a job and everything it started. False if there was nothing left to stop."""
    job = reconcile(store, job)
    supervised = platform_.is_same_process(job.supervisor_pid, job.supervisor_token)
    if supervised:
        # The supervisor holds the whole process tree, so it can do this without guessing.
        store.request_stop(job.id)
        deadline = time.monotonic() + STOP_TIMEOUT
        while time.monotonic() < deadline:
            if not platform_.is_same_process(job.supervisor_pid, job.supervisor_token):
                return True
            time.sleep(0.05)
    elif not job.active:
        return False
    if platform_.is_same_process(job.child_pid, job.child_token):
        platform_.kill_tree(job.child_pid)
    store.finish(job.id, STOPPED, None)
    return True
