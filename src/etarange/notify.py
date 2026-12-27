"""What desktop notifications say. Log output is never included."""

from __future__ import annotations

from etarange import platform_
from etarange.store import DONE, ERROR, Job, Step


def ended_text(job: Job, steps: list[Step], duration: str) -> tuple[str, str] | None:
    """Title and body for a finished job; None when nobody needs to be told."""
    if job.status == DONE:
        step = steps[-1] if steps else None
        count = f"{step.done}/{step.total}, " if step and step.total and not step.percent else ""
        return f"{job.name}: done", f"{count}took {duration}"
    if job.status == ERROR:
        reason = "ended unexpectedly" if job.exit_code is None else f"exit code {job.exit_code}"
        return f"{job.name}: error", f"{reason} after {duration}"
    return None


def waiting_text(job: Job, reason: str) -> tuple[str, str]:
    return f"{job.name}: waiting for you", reason or "The job needs your input."


def send(text: tuple[str, str] | None) -> None:
    if text:
        platform_.show_notification(*text)
