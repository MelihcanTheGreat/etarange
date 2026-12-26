"""Turn job output into progress. Pure functions, no I/O.

Documented line format, one report per line on stdout or stderr:

    ::etarange:: 5/10
    ::etarange:: 5/10 processing intro.wav
    ::etarange:: [Convert] 5/10 processing intro.wav
    ::etarange:: 5                      (total unknown)
    ::etarange:: waiting Approve the storyboard?
    ::etarange:: resumed

Any later count also ends the waiting state.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_COUNT = re.compile(r"(\d{1,12})(?:/(\d{1,12}))?")
_REPORT = re.compile(rf"^\s*::etarange::\s+(?:\[([^\]]+)\]\s+)?{_COUNT.pattern}(?:\s+(.*\S))?\s*$")
_WAIT = re.compile(r"^\s*::etarange::\s+(waiting|resumed)(?:\s+(.*\S))?\s*$")
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
# tqdm leaves its line open, so a report printed next ends up glued to the bar.
_BREAK = re.compile(rb"[\r\n]+|(?<=[^\s\"'`(])(?=::etarange::\s)")
_MAX_PENDING = 64 * 1024


@dataclass(frozen=True)
class Progress:
    done: int
    total: int | None = None
    step: str = ""
    message: str = ""
    percent: bool = False  # done and total are a bare percentage, not a number of items


@dataclass(frozen=True)
class Waiting:
    """The job needs the user; reason is empty when it stops waiting."""

    active: bool
    reason: str = ""


def parse_count(text: str) -> tuple[int, int | None] | None:
    """Parse '5/10' or '5'. Impossible counts such as 11/10 or 0/0 are rejected."""
    match = _COUNT.fullmatch(text.strip())
    if not match:
        return None
    done, total = int(match[1]), int(match[2]) if match[2] else None
    if total is not None and (total == 0 or done > total):
        return None
    return done, total


def parse_line(line: str) -> Progress | Waiting | None:
    if match := _WAIT.match(line):
        return Waiting(match[1] == "waiting", match[2] or "")
    match = _REPORT.match(line)
    if not match:
        return None
    step, done, total, message = match.groups()
    count = parse_count(f"{done}/{total}" if total else done)
    if count is None:
        return None
    return Progress(*count, step=(step or "").strip(), message=message or "")


def clean(text: str) -> str:
    """Drop escape sequences and control characters so output cannot drive our terminal."""
    return _CONTROL.sub("", _ANSI.sub("", text)).replace("\t", " ").strip()


def decode(raw: bytes, fallback: str) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode(fallback, errors="replace")


class LineSplitter:
    """Incrementally split bytes on CR and LF, so redrawn lines count as lines."""

    def __init__(self, fallback: str = "latin-1") -> None:
        self._pending = b""
        self._fallback = fallback

    def feed(self, chunk: bytes) -> list[str]:
        *complete, self._pending = _BREAK.split(self._pending + chunk)
        self._pending = self._pending[-_MAX_PENDING:]
        return [clean(decode(raw, self._fallback)) for raw in complete if raw]

    def peek(self) -> str:
        """The unfinished last line. tqdm ends a line only when it draws the next one."""
        return clean(decode(self._pending, self._fallback))

    def flush(self) -> list[str]:
        return self.feed(b"\n")


def last_visible_line(tail: bytes, fallback: str = "latin-1") -> str:
    """The newest non-empty line that is not one of our own reports."""
    for raw in reversed(_BREAK.split(tail)):
        text = clean(decode(raw, fallback))
        if text and not text.startswith("::etarange::"):
            return text
    return ""
