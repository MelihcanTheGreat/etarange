"""Everything that depends on the operating system lives here."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"


class CommandError(Exception):
    """The command cannot be started safely; the message is meant for the user."""


# --- locations -------------------------------------------------------------


def data_dir() -> Path:
    override = os.environ.get("ETARANGE_DATA_DIR")
    if override:
        path = Path(override)
    elif IS_WINDOWS:
        path = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "etarange"
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / "etarange"
    else:
        path = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "etarange"
    path.mkdir(parents=True, exist_ok=True)
    # Microsoft Store builds of Python silently redirect AppData writes. Resolving
    # after creation yields the location other programs can actually open.
    return Path(os.path.realpath(path))


def console_encoding() -> str:
    """Encoding used by console programs that do not write UTF-8."""
    return "oem" if IS_WINDOWS else "latin-1"


# --- commands --------------------------------------------------------------

_BATCH_UNSAFE = set('&|<>^%!"\r\n')


def resolve_command(argv: list[str]) -> list[str]:
    """Locate the program without involving a shell."""
    found = shutil.which(argv[0])
    if found is None:
        raise CommandError(
            f"command not found: {argv[0]}\n"
            "Shell built-ins, pipes and redirections need an explicit shell, "
            'for example: etarange run -- cmd /c "dir | sort"'
        )
    if not IS_WINDOWS:
        return list(argv)
    resolved = [os.path.abspath(found), *argv[1:]]
    if resolved[0].lower().endswith((".cmd", ".bat")):
        # Windows runs batch files through cmd.exe, which would interpret these.
        for arg in resolved:
            bad = sorted(_BATCH_UNSAFE.intersection(arg))
            if bad:
                raise CommandError(
                    f"{argv[0]} is a batch file, and cmd.exe would interpret {' '.join(map(repr, bad))} "
                    f"in this argument: {arg!r}\nPut the command in a script and run that instead."
                )
    return resolved


# --- starting processes ----------------------------------------------------


def spawn_detached(args: list[str], cwd: Path) -> subprocess.Popen:
    """Start our own Python with args, in the background and outliving this session.

    No handle except the stdin pipe is inherited, so a caller capturing our output
    does not hang until the job ends.
    """
    argv = [sys.executable, *args]
    kwargs = dict(stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=cwd)
    if not IS_WINDOWS:
        return subprocess.Popen(argv, start_new_session=True, **kwargs)
    # A hidden console, unlike DETACHED_PROCESS, keeps console children from popping up windows.
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        return subprocess.Popen(argv, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kwargs)
    except PermissionError:
        return subprocess.Popen(argv, creationflags=flags, **kwargs)


def open_window(argv: list[str], cwd: Path) -> bool:
    """Run argv in a new terminal window. Returns False where that is not supported."""
    if not IS_WINDOWS:
        return False
    for flags in (subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_BREAKAWAY_FROM_JOB, subprocess.CREATE_NEW_CONSOLE):
        try:
            subprocess.Popen(argv, creationflags=flags, cwd=cwd)
            return True
        except OSError:
            continue
    return False


# --- process identity ------------------------------------------------------
# A PID alone can be reused, so it is always paired with the process start time.

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4

    _k32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    _k32.GetStdHandle.argtypes = [wintypes.DWORD]
    _k32.GetStdHandle.restype = wintypes.HANDLE
    _k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _CREATE_SUSPENDED = 0x4

    def enable_ansi() -> None:
        """Let the classic console understand escape sequences; it starts with them off."""
        handle, mode = _k32.GetStdHandle(-11 & 0xFFFFFFFF), wintypes.DWORD()
        if _k32.GetConsoleMode(handle, ctypes.byref(mode)):
            _k32.SetConsoleMode(handle, mode.value | 0x4)

    def _in_job(process_handle: int) -> bool:
        result = wintypes.BOOL()
        return bool(_k32.IsProcessInJob(process_handle, None, ctypes.byref(result)) and result.value)

    def dies_with_session() -> bool:
        """Whether we are stuck in a job object, whose owner may kill its members.

        Job objects nest and only the innermost can be inspected, so try it instead:
        start a harmless process, never let it run, and see whether it got out.
        """
        if not _in_job(-1):  # -1 is the current process
            return False
        flags = _CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB
        system = Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        try:
            probe = subprocess.Popen([system / "cmd.exe", "/c", "exit"], creationflags=flags)
        except OSError:
            return True
        with probe:
            stuck = _in_job(int(probe._handle))
            probe.kill()
        return stuck

    _SYNCHRONIZE = 0x00100000
    _QUERY_LIMITED = 0x1000
    _WAIT_TIMEOUT = 0x102

    def process_start_token(pid: int) -> str | None:
        """Identify a running process, or return None if it is not running."""
        handle = _k32.OpenProcess(_QUERY_LIMITED | _SYNCHRONIZE, False, pid)
        if not handle:
            return None
        try:
            # An exited process stays openable while anyone holds a handle to it.
            if _k32.WaitForSingleObject(handle, 0) != _WAIT_TIMEOUT:
                return None
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if not _k32.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return None
            return str(created.dwHighDateTime << 32 | created.dwLowDateTime)
        finally:
            _k32.CloseHandle(handle)

elif sys.platform.startswith("linux"):

    def process_start_token(pid: int) -> str | None:
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
        except OSError:
            return None
        return None if fields[0] == "Z" else fields[19]

else:

    def process_start_token(pid: int) -> str | None:
        result = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True)
        state, _, started = result.stdout.strip().partition(" ")
        return None if not state or state.startswith("Z") else started.strip()


if not IS_WINDOWS:

    def enable_ansi() -> None:
        pass

    def dies_with_session() -> bool:
        return False


def is_same_process(pid: int | None, token: str | None) -> bool:
    return pid is not None and token is not None and process_start_token(pid) == token
