"""Guess progress from ordinary output: tqdm bars, `12/40`, `5 of 10`, `35%`. No I/O.

Being wrong is worse than being silent. Unmistakable shapes count immediately;
anything else must first behave like progress, that is, keep rising toward the
same total. Dates, versions, paths and measurements are rejected by shape or by
the words around them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from etarange.progress import Progress

COUNT, PERCENT = "count", "percent"

_MAX_LINE = 1000
_MAX_SERIES = 64
_MAX_MESSAGE = 80
# Distinct rising values needed before a shape that could be something else is believed.
_EVIDENCE = {COUNT: 2, PERCENT: 3}

_TQDM = re.compile(
    r"^(?:(?P<label>.*?):\s+)?\s*(?P<percent>\d{1,3})%\|[^|]*\|\s*"
    r"(?P<done>[\d.]+[kKMGTP]?)/(?P<total>[\d.]+[kKMGTP]?)\s*\[\d+:\d\d"
)
_TQDM_OPEN = re.compile(r"^(?:(?P<label>.*?):\s+)?\s*(?P<done>\d+)\s?[^\W\d]*\s\[(?:\d+:)?\d\d:\d\d,")
_COUNT = re.compile(
    r"(?<![\w./\\,-])(?<!\d:)(?P<done>\d{1,9})(?:\s?/\s?|\s+of\s+)(?P<total>\d{1,9})(?![\w/\\%-]|[.,:]\d)"
)
_PERCENT = re.compile(r"(?<![\w.,/\\-])(?:%\s?(?P<a>\d{1,3})(?:[.,]\d+)?|(?P<b>\d{1,3})(?:[.,]\d+)?\s?%)(?![\w%/])")
_CLOCK_NEXT = re.compile(r",?\s+\d{1,2}:\d{2}\b")
_LOG_STAMP = re.compile(r"(?:0\d|1[0-2])[0-3]\d/[0-2]\d[0-5]\d[0-5]\d")  # Chromium: MMDD/HHMMSS
_EMPTY = re.compile(r"\(\s*\)|\[\s*\]")
_DRAWN_BAR = re.compile(r"[=#█▓░━─■▬>-]{4,}|[=#]+>")
_BRACKETED = {"[": "]", "(": ")"}
_WORD = re.compile(r"[^\W\d_]+")
_EDGES = " \t:;,|-–—=>[](){}.…"

# A count right after one of these is progress. They also name the step.
_UNITS = frozenset(
    "epoch step batch file files item items part chunk iteration iter task image frame page scene segment clip video "
    "sample record row document progress "
    "adım dosya parça öğe görev görsel kare sayfa sahne bölüm klip kayıt satır belge ilerleme".split()
)
_NOT_COUNTS = frozenset(
    "retry retries attempt attempts try tries deneme score rating puan rank worker gpu node thread host port "
    "passed failed skipped version sürüm ratio oran".split()
)
_PERCENT_DONE = frozenset("progress complete completed done finished ilerleme tamamlandı tamam bitti".split())
_NOT_PERCENT = frozenset(
    "accuracy acc precision recall confidence coverage loss dropout cpu gpu ram mem memory disk battery usage used full "
    "free volume discount off faster slower smaller larger sparsity quality zoom doğruluk kullanım dolu boş pil "
    "indirim kalite güven".split()
)


@dataclass(frozen=True)
class Candidate:
    kind: str
    label: str
    done: int
    total: int | None
    certain: bool
    message: str


@dataclass
class _Series:
    step: str = ""
    trusted: bool = False
    last: int = -1
    seen: list[tuple[float, Candidate]] = field(default_factory=list)


def _words(text: str) -> list[str]:
    return [word.casefold().replace("i̇", "i") for word in _WORD.findall(text)]


def _message(text: str) -> str:
    text = _EMPTY.sub(" ", _PERCENT.sub(" ", _DRAWN_BAR.sub(" ", text)))
    return " ".join(text.split()).replace(" ,", ",").strip(_EDGES)[:_MAX_MESSAGE]


def _bracketed(line: str, match: re.Match) -> bool:
    before, after = line[: match.start()].rstrip(), line[match.end() :].lstrip()
    return bool(before and after and _BRACKETED.get(before[-1]) == after[0])


def _at_edge(line: str, match: re.Match) -> bool:
    return not line[: match.start()].strip(" [(") or not line[match.end() :].strip(" ])")


def find_candidates(line: str) -> list[Candidate]:
    """Everything in one line that might be progress."""
    line = line[:_MAX_LINE]
    if match := _TQDM.match(line):
        message = _message(match["label"] or "")
        done, total = match["done"], match["total"]
        if done.isdecimal() and total.isdecimal() and 0 < int(total) >= int(done):
            return [Candidate(COUNT, "", int(done), int(total), True, message)]
        return [Candidate(PERCENT, "", min(100, int(match["percent"])), 100, True, message)]
    if match := _TQDM_OPEN.match(line):
        return [Candidate(COUNT, "", int(match["done"]), None, True, _message(match["label"] or ""))]

    has_bar = bool(_DRAWN_BAR.search(line))
    found = []
    counts = list(_COUNT.finditer(line))
    for match in counts:
        done, total = int(match["done"]), int(match["total"])
        before, after = _words(line[: match.start()]), _words(line[match.end() :])
        previous = before[-1] if before else ""
        if total < 2 or done > total or _NOT_COUNTS.intersection((previous, *after[:1])):
            continue
        if done <= 31 and total <= 31 and _CLOCK_NEXT.match(line, match.end()):
            continue  # "05/12 23:59" is a date
        if _LOG_STAMP.fullmatch(match[0]):
            continue
        label = previous if previous in _UNITS else ""
        certain = bool(label) or has_bar or (_bracketed(line, match) and _at_edge(line, match))
        rest = line[: match.start()] + " " + line[match.end() :] if len(counts) == 1 else ""
        found.append(Candidate(COUNT, label, done, total, certain, _message(rest)))
    if found:
        return found

    percents = list(_PERCENT.finditer(line))
    if len(percents) == 1:
        match = percents[0]
        done = int(match["a"] or match["b"])
        words = _words(line)
        near = _words(line[: match.start()])[-1:] + _words(line[match.end() :])[:1]
        certain = has_bar or bool(_PERCENT_DONE.intersection(near)) or (_bracketed(line, match) and _at_edge(line, match))
        if done <= 100 and not _NOT_PERCENT.intersection(near if certain else words):
            rest = line[: match.start()] + " " + line[match.end() :]
            found.append(Candidate(PERCENT, "", done, 100, certain, _message(rest)))
    return found


class Detector:
    """Follows every candidate over time and reports only the believable ones."""

    def __init__(self) -> None:
        self._series: dict[tuple, _Series] = {}

    def feed(self, line: str, at: float) -> list[tuple[float, Progress]]:
        reports: list[tuple[float, Progress]] = []
        for candidate in find_candidates(line):
            key = (candidate.kind, candidate.label, candidate.total)
            series = self._series.get(key)
            if series is None:
                if len(self._series) >= _MAX_SERIES:
                    continue
                series = self._series[key] = _Series()
            reports += self._advance(series, candidate, at)
        return reports

    def _advance(self, series: _Series, new: Candidate, at: float) -> list[tuple[float, Progress]]:
        if series.trusted:
            restarted = new.done <= 1 or series.last == new.total
            if new.done < series.last and not restarted:
                return []  # parallel workers finishing out of order
            series.last = new.done
            return [(at, self._progress(series, new))]

        if series.seen and new.done < series.last:
            series.seen.clear()
        if not series.seen or new.done > series.last:
            series.seen.append((at, new))
            series.last = new.done
        if not new.certain and len(series.seen) < _EVIDENCE[new.kind]:
            return []
        series.step = self._name(new)
        series.trusted = True
        reports = [(when, self._progress(series, candidate)) for when, candidate in series.seen]
        series.seen.clear()
        return reports

    def _name(self, candidate: Candidate) -> str:
        """Unlabelled bars share no name unless several exist; then their size tells them apart."""
        taken = {series.step for series in self._series.values() if series.trusted}
        sized = f"{candidate.label} of {candidate.total or 'unknown'}".strip()
        names = (candidate.label, sized, f"{sized} ({candidate.kind})")
        return next(name for name in names if name not in taken)

    @staticmethod
    def _progress(series: _Series, candidate: Candidate) -> Progress:
        return Progress(
            candidate.done, candidate.total, series.step, candidate.message, percent=candidate.kind == PERCENT
        )
