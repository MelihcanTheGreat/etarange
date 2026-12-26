"""Command line entry point."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

from rich.console import Console

from etarange import platform_, ui
from etarange.launcher import launch, module_args, reconcile
from etarange.progress import Progress, parse_count
from etarange.store import ERROR, Job, Store


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="etarange", description="Run long jobs detached and watch their progress.")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser(
        "run", help="start a job in the background", usage='etarange run [--name NAME] [--no-window] -- COMMAND [ARGS...]'
    )
    run.add_argument("--name", help="display name (default: the program name)")
    run.add_argument("--no-window", action="store_true", help="do not open a watch window")

    watch = commands.add_parser("watch", help="follow a job live; closing it does not stop the job")
    watch.add_argument("id", nargs="?", type=int, help="default: the newest job")
    watch.add_argument("--hold", action="store_true", help=argparse.SUPPRESS)

    commands.add_parser("list", help="show all jobs")

    logs = commands.add_parser("logs", help="print a job's output")
    logs.add_argument("id", type=int)
    logs.add_argument("--path", action="store_true", help="print only the log file's location")

    update = commands.add_parser("update", help="report progress from inside a running job")
    update.add_argument("count", metavar="DONE[/TOTAL]", nargs="?")
    update.add_argument("--step", default="")
    update.add_argument("--message", default="")
    waiting = update.add_mutually_exclusive_group()
    waiting.add_argument("--waiting", metavar="REASON", help="the job needs the user, for example an approval")
    waiting.add_argument("--resume", action="store_true", help="the job continues after waiting")
    update.add_argument("--job", type=int, help="default: the job this runs in")
    return parser


def fail(message: str) -> int:
    print(f"etarange: {message}", file=sys.stderr)
    return 2


def find_job(store: Store, job_id: int | None) -> Job:
    job = store.latest_job() if job_id is None else store.job(job_id)
    if job is None:
        raise platform_.CommandError("no jobs yet" if job_id is None else f"no job with id {job_id}")
    return job


def cmd_run(args: argparse.Namespace, command: list[str], store: Store, root: Path) -> int:
    if not command:
        return fail('put the command after "--", for example: etarange run --name video -- python render.py')
    job = launch(store, root, args.name or Path(command[0]).stem, command)
    if job.status == ERROR and job.child_pid is None:
        return fail(f"job {job.id} failed: {job.note}")
    print(f"job {job.id} started: {job.name}")
    print(f"log:   {job.log_path}")
    print(f"watch: etarange watch {job.id}")
    if job.session_bound:
        print(
            "warning: this session does not let processes leave it, so the job may be killed when the session closes",
            file=sys.stderr,
        )
    if not args.no_window and not platform_.open_window(
        [sys.executable, *module_args("etarange", "watch", str(job.id), "--hold")], cwd=root
    ):
        print("could not open a window here; use the watch command above", file=sys.stderr)
    return 0


def cmd_watch(args: argparse.Namespace, store: Store) -> int:
    platform_.enable_ansi()  # before rich looks at the console
    console = Console()
    job = find_job(store, args.id)
    try:
        job = ui.watch(store, job, console)
        if args.hold:
            input("\nPress Enter to close this window. ")
    except (KeyboardInterrupt, EOFError):
        if store.job(job.id).active:
            console.print(f"Stopped watching. Job {job.id} keeps running.")
    return 0


def cmd_logs(args: argparse.Namespace, store: Store) -> int:
    job = find_job(store, args.id)
    if args.path:
        print(job.log_path)
        return 0
    sys.stdout.flush()
    if sys.stdout.isatty():
        with open(job.log_path, encoding="utf-8", errors="replace", newline="") as log:
            shutil.copyfileobj(log, sys.stdout)
    else:
        with open(job.log_path, "rb") as log:
            shutil.copyfileobj(log, sys.stdout.buffer)
    return 0


def cmd_update(args: argparse.Namespace, store: Store) -> int:
    if args.count is None and args.waiting is None and not args.resume:
        return fail("nothing to report; give DONE/TOTAL, --waiting REASON or --resume")
    if args.count is None and (args.step or args.message):
        return fail("--step and --message need a count such as 5/10")
    count = parse_count(args.count) if args.count is not None else None
    if args.count is not None and count is None:
        return fail(f"invalid progress {args.count!r}; use DONE/TOTAL such as 5/10, or DONE if the total is unknown")
    job_id = args.job
    if job_id is None:
        inherited = os.environ.get("ETARANGE_JOB_ID", "")
        if not inherited.isdecimal():
            return fail("not running inside a job; pass --job ID")
        job_id = int(inherited)
    job = find_job(store, job_id)
    if not job.active:
        return fail(f"job {job.id} has already ended ({job.status})")
    if count is not None:
        store.record(job.id, Progress(*count, step=args.step, message=args.message), "update")
    if args.waiting is not None:
        store.set_waiting(job.id, args.waiting)
    elif args.resume:
        store.resume(job.id)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        if not stream.isatty() and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    # Split by hand so the job's own arguments are never interpreted by argparse.
    command: list[str] = []
    if argv[:1] == ["run"] and "--" in argv:
        cut = argv.index("--")
        argv, command = argv[:cut], argv[cut + 1 :]
    args = build_parser().parse_args(argv)
    root = platform_.data_dir()
    store = Store(root)
    try:
        if args.command == "run":
            return cmd_run(args, command, store, root)
        if args.command == "watch":
            return cmd_watch(args, store)
        if args.command == "logs":
            return cmd_logs(args, store)
        if args.command == "update":
            return cmd_update(args, store)
        jobs = [reconcile(store, job) for job in store.jobs()]
        Console().print(ui.job_table(store, jobs, time.time()) if jobs else "no jobs yet")
        return 0
    except platform_.CommandError as error:
        return fail(str(error))
    finally:
        store.close()
