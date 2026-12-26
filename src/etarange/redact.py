"""Best-effort masking of well-known secret shapes. Not a guarantee."""

from __future__ import annotations

import re
from collections.abc import Sequence

MASK = "***"

_SECRET_WORD = (
    r"(?:pass(?:word|wd|phrase)?|secret|token|api[-_]?key|access[-_]?key|private[-_]?key"
    r"|auth(?:orization)?|credentials?)"
)
_SECRET_NAME = rf"[\w-]*{_SECRET_WORD}"
_FLAG = re.compile(rf"^(?:--?|/){_SECRET_NAME}$", re.IGNORECASE)
_ASSIGNMENT = re.compile(rf"(?i)({_SECRET_NAME}[\"']?\s*[=:]\s*)(?!//)(\"[^\"]*\"|'[^']*'|[^\s&;,]+)")
_SCHEME = re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{6,}")
_URL_USERINFO = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s:/@]*):[^\s/@]+@", re.IGNORECASE)
_KNOWN_TOKENS = re.compile(
    r"\bsk-[\w-]{16,}"
    r"|\bgh[pousr]_\w{20,}"
    r"|\bgithub_pat_\w{20,}"
    r"|\bglpat-[\w-]{16,}"
    r"|\bhf_\w{20,}"
    r"|\bpypi-[\w-]{20,}"
    r"|\bxox[abprs]-[\w-]{10,}"
    r"|\bA(?:KIA|SIA)[A-Z0-9]{16}\b"
    r"|\bAIza[\w-]{30,}"
    r"|\b\d{8,10}:[\w-]{35}\b"  # Telegram bot token
    r"|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*"  # JWT
)


def mask_text(text: str) -> str:
    text = _SCHEME.sub(rf"\1 {MASK}", text)
    text = _URL_USERINFO.sub(rf"\1:{MASK}@", text)
    text = _KNOWN_TOKENS.sub(MASK, text)
    return _ASSIGNMENT.sub(rf"\1{MASK}", text)


def mask_command(argv: Sequence[str]) -> list[str]:
    masked: list[str] = []
    hide_next = False
    for arg in argv:
        if hide_next:
            masked.append(MASK)
            hide_next = False
            continue
        hide_next = bool(_FLAG.match(arg))
        masked.append(mask_text(arg))
    return masked
