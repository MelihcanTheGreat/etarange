"""SQLite records of jobs, their steps and every progress sample."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, fields
from pathlib import Path

from etarange.estimator import Point, Timeline, Track, active_seconds, thinned
from etarange.progress import Progress
from etarange.redact import mask_text

STARTING, RUNNING, WAITING, STALLED = "starting", "running", "waiting", "stalled"
DONE, ERROR, STOPPED = "done", "error", "stopped"
ACTIVE = (STARTING, RUNNING, WAITING, STALLED)
USER, SLEEP = "user", "sleep"  # kinds of pauses
HISTORY_RUNS = 10
OPEN_ATTEMPTS = 8
WINDOW_OPENS_WITHIN = 15.0  # seconds a new window has to report in
# Sample spacing as a share of the step's age: precise early on, bounded for week-long jobs.
SAMPLE_SPACING = 0.002
AUTO = "auto"  # source of guessed progress; anything the job reports itself replaces it

# One script per schema version, applied in order. No semicolons except between statements.
_MIGRATIONS = [
    """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    cwd TEXT NOT NULL,
    command TEXT NOT NULL,  -- masked, for display only
    status TEXT NOT NULL,
    log_path TEXT NOT NULL,
    created_at REAL NOT NULL,
    started_at REAL,
    ended_at REAL,
    exit_code INTEGER,
    note TEXT NOT NULL DEFAULT '',
    supervisor_pid INTEGER, supervisor_token TEXT,
    session_bound INTEGER NOT NULL DEFAULT 0,  -- may be killed with the launching session
    child_pid INTEGER, child_token TEXT
);
CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    done INTEGER NOT NULL,
    total INTEGER,
    message TEXT NOT NULL,
    started_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (job_id, name)
);
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY,
    step_id INTEGER NOT NULL REFERENCES steps(id) ON DELETE CASCADE,
    at REAL NOT NULL,
    done INTEGER NOT NULL,
    total INTEGER,
    source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS samples_by_step ON samples(step_id, at);
""",
    """
ALTER TABLE steps ADD COLUMN source TEXT NOT NULL DEFAULT 'line';
ALTER TABLE steps ADD COLUMN percent INTEGER NOT NULL DEFAULT 0;
CREATE TABLE pauses (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL
);
CREATE INDEX pauses_by_job ON pauses(job_id, started_at);
""",
    """
ALTER TABLE pauses ADD COLUMN kind TEXT NOT NULL DEFAULT 'user';
CREATE INDEX jobs_by_key ON jobs(name, cwd);
""",
    """
ALTER TABLE jobs ADD COLUMN stop_requested INTEGER NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN last_sign_at REAL;
""",
    """
CREATE TABLE window (  -- the one shared window, if open
    id INTEGER PRIMARY KEY CHECK (id = 1),
    pid INTEGER, token TEXT,  -- empty while it is being opened
    claimed_at REAL NOT NULL
);
""",
]


@dataclass(frozen=True)
class Job:
    id: int
    name: str
    cwd: str
    command: str
    status: str
    log_path: str
    created_at: float
    started_at: float | None
    ended_at: float | None
    exit_code: int | None
    note: str
    supervisor_pid: int | None
    supervisor_token: str | None
    session_bound: int
    child_pid: int | None
    child_token: str | None
    stop_requested: int
    last_sign_at: float | None  # last output or progress

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Job:
        # Ignore columns added by a newer version while this process was running.
        return cls(**{field.name: row[field.name] for field in fields(cls)})

    @property
    def active(self) -> bool:
        return self.status in ACTIVE


@dataclass(frozen=True)
class Step:
    name: str
    done: int
    total: int | None
    message: str
    started_at: float
    updated_at: float
    percent: int = 0


@dataclass(frozen=True)
class Pause:
    reason: str
    started_at: float
    ended_at: float | None
    kind: str = USER


class Store:
    def __init__(self, root: Path) -> None:
        self.logs = root / "logs"
        self.logs.mkdir(parents=True, exist_ok=True)
        self._db = self._connect(root / "etarange.db")
        if self._version() > len(_MIGRATIONS):
            raise RuntimeError("the job database was written by a newer etarange; please upgrade")
        if self._version() < len(_MIGRATIONS):
            self._migrate()

    @staticmethod
    def _connect(path: Path) -> sqlite3.Connection:
        """Open and read once. Windows may briefly refuse while the last other user is closing the file."""
        for attempt in range(OPEN_ATTEMPTS):
            db = sqlite3.connect(path, timeout=10, isolation_level=None)
            db.row_factory = sqlite3.Row
            try:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("PRAGMA user_version").fetchone()
                return db
            except sqlite3.OperationalError:
                db.close()
                if attempt == OPEN_ATTEMPTS - 1:
                    raise
                time.sleep(0.05 * (attempt + 1))
        raise AssertionError("unreachable")

    def _version(self) -> int:
        return self._db.execute("PRAGMA user_version").fetchone()[0]

    def _migrate(self) -> None:
        self._db.execute("PRAGMA journal_mode = WAL")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            for script in _MIGRATIONS[self._version() :]:  # re-read: another process may have done it
                for statement in script.split(";"):
                    self._db.execute(statement)
            self._db.execute(f"PRAGMA user_version = {len(_MIGRATIONS)}")

    def close(self) -> None:
        self._db.close()

    # --- jobs ---

    def create_job(self, name: str, cwd: str, command: str) -> Job:
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            job_id = self._db.execute(
                "INSERT INTO jobs (name, cwd, command, status, log_path, created_at) VALUES (?, ?, ?, ?, '', ?)",
                (name, cwd, command, STARTING, time.time()),
            ).lastrowid
            path = self.logs / f"{job_id}.log"
            self._db.execute("UPDATE jobs SET log_path = ? WHERE id = ?", (str(path), job_id))
        path.touch()
        return self.job(job_id)

    def job(self, job_id: int) -> Job | None:
        row = self._db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return Job.from_row(row) if row else None

    def jobs(self) -> list[Job]:
        return [Job.from_row(row) for row in self._db.execute("SELECT * FROM jobs ORDER BY id DESC")]

    def latest_job(self) -> Job | None:
        row = self._db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
        return Job.from_row(row) if row else None

    # --- the shared window ---

    def window_jobs(self, since: float, ended: int) -> list[Job]:
        """Every unfinished job, then the last few that ended after a moment."""
        rows = self._db.execute("SELECT * FROM jobs WHERE ended_at IS NULL ORDER BY id").fetchall()
        rows += self._db.execute("SELECT * FROM jobs WHERE ended_at >= ? ORDER BY ended_at DESC LIMIT ?", (since, ended))
        return [Job.from_row(row) for row in rows]

    def claim_window(self, is_alive: Callable[[int, str], bool], pid: int | None = None, token: str | None = None) -> bool:
        """Reserve the window before opening it, or, with a pid, take it over from inside.

        False if there is one already. One transaction, so that jobs started at the same
        moment cannot both open a window.
        """
        now = time.time()
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if row := self._db.execute("SELECT * FROM window").fetchone():
                if row["pid"] is not None:
                    taken = is_alive(row["pid"], row["token"])
                else:
                    taken = pid is None and 0 <= now - row["claimed_at"] < WINDOW_OPENS_WITHIN
                if taken:
                    return False
            self._db.execute("INSERT OR REPLACE INTO window VALUES (1, ?, ?, ?)", (pid, token, now))
        return True

    def release_window(self, pid: int | None = None) -> None:
        self._db.execute("DELETE FROM window WHERE pid IS ?", (pid,))

    # --- a job's life ---

    def set_supervisor(self, job_id: int, pid: int, token: str | None, session_bound: bool) -> None:
        self._db.execute(
            "UPDATE jobs SET supervisor_pid = ?, supervisor_token = ?, session_bound = ? WHERE id = ?",
            (pid, token, session_bound, job_id),
        )

    def set_running(self, job_id: int, pid: int, token: str | None) -> None:
        self._db.execute(
            "UPDATE jobs SET status = ?, started_at = ?, child_pid = ?, child_token = ? WHERE id = ?",
            (RUNNING, time.time(), pid, token, job_id),
        )

    def finish(self, job_id: int, status: str, exit_code: int | None, note: str = "", at: float | None = None) -> None:
        """Record the end once; whoever reports it first wins."""
        at = at or time.time()
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._db.execute(
                "UPDATE jobs SET status = ?, exit_code = ?, note = ?, ended_at = ? WHERE id = ? AND ended_at IS NULL",
                (status, exit_code, mask_text(note), at, job_id),
            )
            self._end_pause(job_id, at)

    def set_note(self, job_id: int, note: str) -> None:
        self._db.execute("UPDATE jobs SET note = ? WHERE id = ?", (note, job_id))

    def request_stop(self, job_id: int) -> None:
        self._db.execute("UPDATE jobs SET stop_requested = 1 WHERE id = ?", (job_id,))

    def set_last_sign(self, job_id: int, at: float) -> None:
        self._db.execute("UPDATE jobs SET last_sign_at = ? WHERE id = ?", (at, job_id))

    def set_stalled(self, job_id: int, stalled: bool) -> None:
        before, after = (RUNNING, STALLED) if stalled else (STALLED, RUNNING)
        self._db.execute("UPDATE jobs SET status = ? WHERE id = ? AND status = ?", (after, job_id, before))

    def last_report_at(self, job_id: int) -> float:
        """When progress was last reported, whoever reported it."""
        query = "SELECT coalesce(max(updated_at), 0) FROM steps WHERE job_id = ?"
        return self._db.execute(query, (job_id,)).fetchone()[0]

    # --- waiting for the user ---

    def set_waiting(self, job_id: int, reason: str) -> None:
        now = time.time()
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            changed = self._db.execute(
                "UPDATE jobs SET status = ? WHERE id = ? AND status IN (?, ?, ?)",
                (WAITING, job_id, RUNNING, WAITING, STALLED),
            ).rowcount
            if changed:
                self._end_pause(job_id, now)
                self._db.execute(
                    "INSERT INTO pauses (job_id, reason, started_at) VALUES (?, ?, ?)", (job_id, mask_text(reason), now)
                )

    def resume(self, job_id: int) -> None:
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._resume(job_id, time.time())

    def _resume(self, job_id: int, at: float) -> None:
        self._db.execute("UPDATE jobs SET status = ? WHERE id = ? AND status IN (?, ?)", (RUNNING, job_id, WAITING, STALLED))
        self._end_pause(job_id, at)

    def _end_pause(self, job_id: int, at: float) -> None:
        self._db.execute(
            "UPDATE pauses SET ended_at = max(started_at, ?) WHERE job_id = ? AND ended_at IS NULL", (at, job_id)
        )

    def add_sleep(self, job_id: int, started_at: float, ended_at: float) -> None:
        self._db.execute(
            "INSERT INTO pauses (job_id, reason, started_at, ended_at, kind) VALUES (?, '', ?, ?, ?)",
            (job_id, started_at, ended_at, SLEEP),
        )

    def pauses(self, job_id: int) -> list[Pause]:
        rows = self._db.execute(
            "SELECT reason, started_at, ended_at, kind FROM pauses WHERE job_id = ? ORDER BY id", (job_id,)
        )
        return [Pause(**row) for row in rows]

    # --- progress ---

    def record(self, job_id: int, progress: Progress, source: str, at: float | None = None) -> None:
        now = at or time.time()
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if source == AUTO:
                reported = "SELECT 1 FROM steps WHERE job_id = ? AND source != ?"
                if self._db.execute(reported, (job_id, AUTO)).fetchone():
                    return
            else:
                self._db.execute("DELETE FROM steps WHERE job_id = ? AND source = ?", (job_id, AUTO))
                self._resume(job_id, now)
            step_id, step_started = self._db.execute(
                """INSERT INTO steps (job_id, name, done, total, message, started_at, updated_at, source, percent)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (job_id, name) DO UPDATE SET
                       done = excluded.done, total = excluded.total,
                       message = excluded.message, updated_at = excluded.updated_at,
                       source = excluded.source, percent = excluded.percent
                   RETURNING id, started_at""",
                (
                    job_id, progress.step, progress.done, progress.total, mask_text(progress.message),
                    now, now, source, progress.percent,
                ),  # fmt: skip
            ).fetchone()
            last = self._db.execute(
                "SELECT at, done, total FROM samples WHERE step_id = ? ORDER BY id DESC LIMIT 1", (step_id,)
            ).fetchone()
            dense = last and now - last["at"] < SAMPLE_SPACING * (now - step_started)
            if dense and progress.done >= last["done"] and progress.total == last["total"]:
                return  # the step itself is up to date, only the fine-grained trace is thinned
            self._db.execute(
                "INSERT INTO samples (step_id, at, done, total, source) VALUES (?, ?, ?, ?, ?)",
                (step_id, now, progress.done, progress.total, source),
            )

    def steps(self, job_id: int) -> list[Step]:
        rows = self._db.execute(
            "SELECT name, done, total, message, started_at, updated_at, percent FROM steps WHERE job_id = ? ORDER BY id",
            (job_id,),
        )
        return [Step(**row) for row in rows]

    # --- input for the estimator ---

    def timeline(self, job: Job, now: float) -> Timeline:
        """The job's progress in active seconds, up to now or its end."""
        start = job.started_at or job.created_at
        pauses = [(pause.started_at, pause.ended_at) for pause in self.pauses(job.id)]

        def active(at: float) -> float:
            return active_seconds(start, at, pauses)

        points: dict[int, list[Point]] = {}
        rows = self._db.execute(
            """SELECT step_id, at, samples.done, samples.total FROM samples JOIN steps ON steps.id = step_id
               WHERE job_id = ? ORDER BY samples.id""",
            (job.id,),
        )
        for step_id, at, done, total in rows:
            points.setdefault(step_id, []).append(Point(active(at), done, total))
        tracks = []
        for step in self._db.execute("SELECT * FROM steps WHERE job_id = ? ORDER BY id", (job.id,)):
            track = points.get(step["id"], [])
            newest = Point(active(step["updated_at"]), step["done"], step["total"])
            if not track or track[-1][1:] != newest[1:]:
                track.append(newest)  # its sample was thinned out
            tracks.append(Track(step["name"], tuple(track)))
        return Timeline(active(job.ended_at or now), tuple(tracks))

    def earlier_runs(self, job: Job) -> list[Job]:
        """Successful runs of the same job, that is, same name and folder, newest first."""
        rows = self._db.execute(
            """SELECT * FROM jobs WHERE name = ? AND cwd = ? AND id < ? AND status = ? AND ended_at <= ?
               ORDER BY id DESC LIMIT ?""",
            (job.name, job.cwd, job.id, DONE, job.started_at or job.created_at, HISTORY_RUNS),
        )
        return [Job.from_row(row) for row in rows]

    def history(self, job: Job) -> list[Timeline]:
        return [thinned(self.timeline(past, past.ended_at)) for past in self.earlier_runs(job)]
