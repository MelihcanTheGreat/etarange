"""What desktop notifications say. Log output is never included."""

from __future__ import annotations

from etarange import platform_
from etarange.store import DONE, ERROR, Job, Step


def ended_text(job: Job, steps: list[Step], duration: str) -> tuple[str, str] | None:
    """Title and body for a finished job; None when nobody needs to be told."""
    step = steps[-1] if steps and steps[-1].total and not steps[-1].percent else None
    if job.status == DONE:
        if step and step.done == step.total:
            return f"{job.name} is finished", f"All {step.total} done in {duration}."
        return f"{job.name} is finished", f"It took {duration}."
    if job.status == ERROR:
        if step and step.done < step.total:
            return f"{job.name} failed", f"It stopped at {step.done} of {step.total} after {duration}."
        return f"{job.name} failed", f"It ended with an error after {duration}."
    return None


def waiting_text(job: Job, reason: str) -> tuple[str, str]:
    return f"{job.name} needs you", reason or "It is waiting for your answer."


def send(text: tuple[str, str] | None) -> None:
    if text:
        platform_.show_notification(*text)
