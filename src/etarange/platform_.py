"""Everything that depends on the operating system lives here."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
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
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p
    ]  # fmt: skip
    _k32.GenerateConsoleCtrlEvent.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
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

    def enter_pressed() -> bool:
        """Whether Enter was pressed since the last call. Never waits."""
        import msvcrt

        while msvcrt.kbhit():
            if msvcrt.getwch() in "\r\n":
                return True
        return False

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

    def enter_pressed() -> bool:
        import select

        ready = select.select([sys.stdin], [], [], 0)[0]
        return bool(ready and sys.stdin.readline())

    def dies_with_session() -> bool:
        return False


# --- a job's process tree ----------------------------------------------------

if IS_WINDOWS:

    class _Accounting(ctypes.Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        _fields_ = [
            ("user_time", ctypes.c_int64),
            ("kernel_time", ctypes.c_int64),
            ("period_user_time", ctypes.c_int64),
            ("period_kernel_time", ctypes.c_int64),
            ("page_faults", wintypes.DWORD),
            ("total", wintypes.DWORD),
            ("active", wintypes.DWORD),
            ("terminated", wintypes.DWORD),
        ]

    class _BasicLimits(ctypes.Structure):  # JOBOBJECT_BASIC_LIMIT_INFORMATION
        _fields_ = [
            ("process_time", ctypes.c_int64),
            ("job_time", ctypes.c_int64),
            ("flags", wintypes.DWORD),
            ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t),
            ("active_limit", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    class _Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("basic", _BasicLimits), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    _BREAKAWAY_OK = 0x800  # only honoured in the extended structure

    class _ProcessEntry(ctypes.Structure):  # PROCESSENTRY32W
        _fields_ = [
            ("size", wintypes.DWORD),
            ("usage", wintypes.DWORD),
            ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t),
            ("module", wintypes.DWORD),
            ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD),
            ("priority", ctypes.c_long),
            ("flags", wintypes.DWORD),
            ("name", wintypes.WCHAR * 260),
        ]

    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Process32FirstW.argtypes = _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _PROCESS_TERMINATE = 0x1

    def _parents() -> dict[int, int]:
        """pid -> parent pid for every running process."""
        snapshot = _k32.CreateToolhelp32Snapshot(0x2, 0)
        entry, result = _ProcessEntry(), {}
        entry.size = ctypes.sizeof(entry)
        more = _k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            result[entry.pid] = entry.parent
            more = _k32.Process32NextW(snapshot, ctypes.byref(entry))
        _k32.CloseHandle(snapshot)
        return result

    class _Process:
        """A handle to one exact process; an open handle also keeps its pid from being reused."""

        def __init__(self, pid: int) -> None:
            self.handle = _k32.OpenProcess(_QUERY_LIMITED | _SYNCHRONIZE | _PROCESS_TERMINATE, False, pid)
            self.created = self.cpu = 0.0
            self.refresh()

        def refresh(self) -> None:
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            times = [ctypes.byref(t) for t in (created, exited, kernel, user)]
            if self.handle and _k32.GetProcessTimes(self.handle, *times):
                self.created, kernel_s, user_s = (
                    (t.dwHighDateTime << 32 | t.dwLowDateTime) / 1e7 for t in (created, kernel, user)
                )
                self.cpu = kernel_s + user_s

        def alive(self) -> bool:
            return bool(self.handle) and _k32.WaitForSingleObject(self.handle, 0) == _WAIT_TIMEOUT

        def kill(self) -> None:
            _k32.TerminateProcess(self.handle, 1)

        def __del__(self) -> None:
            if self.handle:
                _k32.CloseHandle(self.handle)

    class ProcessTree:
        """A command and everything it starts, held together by a job object.

        Closing the job object does not end its members, so the work outlives us.
        Packaged programs, such as Python from the Microsoft Store, are started outside
        of it by Windows. Those descendants are found through their parents instead.
        """

        def __init__(self, argv: list[str], **kwargs) -> None:
            self._job = _k32.CreateJobObjectW(None, None)
            # A job may start another etarange job, which has to outlive it. We still see it as a descendant.
            limits = _Limits(basic=_BasicLimits(flags=_BREAKAWAY_OK))
            _k32.SetInformationJobObject(self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            # Suspended until it is a member, so no descendant can slip out.
            flags = _CREATE_SUSPENDED | subprocess.CREATE_NEW_PROCESS_GROUP
            self.root = subprocess.Popen(argv, creationflags=flags, **kwargs)
            handle = int(self.root._handle)
            self._whole = bool(self._job and _k32.AssignProcessToJobObject(self._job, handle))
            self._known = {self.root.pid: _Process(self.root.pid)}  # every descendant seen so far
            self._outside: list[_Process] = []
            self._searched = 0.0
            self._started = time.monotonic()
            _ntdll.NtResumeProcess(handle)

        def _search(self) -> None:
            """Remember descendants while their parents, the only link to them, still exist."""
            self._searched = time.monotonic()
            parents, found = _parents(), True
            while found:
                found = False
                for pid, parent in parents.items():
                    if pid in self._known or parent not in self._known:
                        continue
                    process = _Process(pid)
                    # An older "child" belongs to an earlier owner of the parent's pid.
                    if not process.handle or process.created < self._known[parent].created:
                        continue
                    self._known[pid] = process
                    found = True
                    if not self._holds(process):
                        self._outside.append(process)

        def _holds(self, process: _Process) -> bool:
            result = wintypes.BOOL()
            _k32.IsProcessInJob(process.handle, self._job, ctypes.byref(result))
            return self._whole and bool(result.value)

        def _accounting(self) -> _Accounting | None:
            info = _Accounting()
            ok = self._whole and _k32.QueryInformationJobObject(
                self._job, 1, ctypes.byref(info), ctypes.sizeof(info), None
            )
            return info if ok else None

        def alive(self) -> int:
            """Number of processes still running, the command itself included."""
            self._search()
            info = self._accounting()
            inside = info.active if info else int(self.root.poll() is None)
            return inside + sum(process.alive() for process in self._outside)

        def cpu_seconds(self) -> float | None:
            # Also the regular occasion to look for descendants: often at first, then rarely.
            if time.monotonic() - self._searched >= (0.2 if time.monotonic() - self._started < 5 else 2):
                self._search()
            info = self._accounting()
            if not info:
                return None
            for process in self._outside:
                process.refresh()
            return (info.user_time + info.kernel_time) / 1e7 + sum(process.cpu for process in self._outside)

        def interrupt(self) -> None:
            """Ask politely, like Ctrl+Break in a console."""
            self._search()
            _k32.GenerateConsoleCtrlEvent(1, self.root.pid)

        def kill(self) -> None:
            for _ in range(5):  # again, in case something was just being started
                self._search()
                if not (self._whole and _k32.TerminateJobObject(self._job, 1)):
                    self.root.kill()
                for process in self._outside:
                    process.kill()
                time.sleep(0.05)
                if not self.alive():
                    break

    def kill_tree(pid: int) -> None:
        """End a process and its descendants when no ProcessTree is at hand."""
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        subprocess.run(
            [taskkill, "/T", "/F", "/PID", str(pid)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW
        )

else:

    class ProcessTree:
        """A command and everything it starts, held together by a process group."""

        def __init__(self, argv: list[str], **kwargs) -> None:
            self.root = subprocess.Popen(argv, start_new_session=True, **kwargs)

        def _signal(self, number: int) -> bool:
            try:
                os.killpg(self.root.pid, number)
            except (ProcessLookupError, PermissionError):
                return False
            return True

        def alive(self) -> int:
            self.root.poll()  # a finished but unreaped command would count as alive
            return int(self._signal(0))

        def cpu_seconds(self) -> float | None:
            return None

        def interrupt(self) -> None:
            self._signal(signal.SIGTERM)

        def kill(self) -> None:
            self._signal(signal.SIGKILL)

    def kill_tree(pid: int) -> None:
        try:
            os.killpg(pid, signal.SIGKILL)  # every job leads its own group
        except (ProcessLookupError, PermissionError):
            pass


def stop_tree(tree: ProcessTree, grace: float) -> None:
    """Give the job a moment to clean up, then end whatever is left of it."""
    tree.interrupt()
    deadline = time.monotonic() + grace
    while tree.alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if tree.alive():
        tree.kill()


# --- desktop notifications ---------------------------------------------------

APP_ID = "etarange"

# Constant script: the text arrives through the environment and is never parsed as code.
_TOAST = """
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent('ToastText02')
$lines = $xml.GetElementsByTagName('text')
[void]$lines.Item(0).AppendChild($xml.CreateTextNode($env:ETARANGE_TITLE))
[void]$lines.Item(1).AppendChild($xml.CreateTextNode($env:ETARANGE_BODY))
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:ETARANGE_APP).Show($toast)
"""


def show_notification(title: str, body: str) -> None:
    """Best effort and without waiting: a missing notification must never hurt a job."""
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if IS_WINDOWS:
            _register_app()
            shell = Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32/WindowsPowerShell/v1.0/powershell.exe")
            subprocess.Popen(
                [shell, "-NoProfile", "-NonInteractive", "-Command", _TOAST],
                env={**os.environ, "ETARANGE_TITLE": title, "ETARANGE_BODY": body, "ETARANGE_APP": APP_ID},
                creationflags=subprocess.CREATE_NO_WINDOW,
                **quiet,
            )
        elif sys.platform == "darwin":
            script = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
            subprocess.Popen(["osascript", "-e", script, title, body], **quiet)
        else:
            subprocess.Popen(["notify-send", "--app-name", APP_ID, "--", title, body], **quiet)
    except OSError:
        pass


def _register_app() -> None:
    """Show a readable sender on notifications, through a key of the current user."""
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{APP_ID}") as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_ID)


def is_same_process(pid: int | None, token: str | None) -> bool:
    return pid is not None and token is not None and process_start_token(pid) == token
