"""End-to-end: real processes, real files."""

import subprocess
import sys
import time

import pytest

from conftest import FAKE_AUDIO
from etarange import platform_
from etarange.store import DONE, ERROR, RUNNING

windows_only = pytest.mark.skipif(not platform_.IS_WINDOWS, reason="Windows only")


def test_success_with_progress_log_and_turkish_paths(cli):
    script = cli.cwd / "ışık işi.py"
    script.write_text(
        "import os, sys\nprint('::etarange:: [Dönüştür] 2/2 bitti ğüşİı')\nprint(os.getcwd())\nprint(sys.argv[1])",
        encoding="utf-8",
    )
    cli("run", "--name", "Çığ", "--no-window", "--", sys.executable, script, "a & b | %PATH% \"q\"")
    job = cli.wait_end()
    assert (job.name, job.status, job.exit_code) == ("Çığ", DONE, 0)
    step = cli.steps()[0]
    assert (step.name, step.done, step.total, step.message) == ("Dönüştür", 2, 2, "bitti ğüşİı")
    assert cli("logs", 1).stdout.splitlines()[1:] == [str(cli.cwd), 'a & b | %PATH% "q"']
    assert list(cli.cwd.iterdir()) == [script], "nothing may be left in the project folder"


def test_crash_is_an_error_not_done(cli):
    cli("run", "--no-window", "--", sys.executable, FAKE_AUDIO, 4, 0.05, "--crash-at", 3)
    job = cli.wait_end()
    assert (job.status, job.exit_code) == (ERROR, 1)
    assert (cli.steps()[0].done, cli.steps()[0].total) == (2, 4)
    assert "cannot decode" in cli("logs", 1).stdout


def test_missing_command(cli):
    result = cli("run", "--no-window", "--", "no-such-program-xyz", check=False)
    assert result.returncode == 2 and "command not found" in result.stderr


def test_update_from_inside_the_job(cli):
    code = (
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, '-m', 'etarange', 'update', '3/7', '--step', 'Render', '--message', 'x'], check=True)"
    )
    cli("run", "--no-window", "--", sys.executable, "-c", code)
    assert cli.wait_end().status == DONE
    step = cli.steps()[0]
    assert (step.name, step.done, step.total) == ("Render", 3, 7)


def test_update_rejects_bad_input(cli):
    assert "invalid progress" in cli("update", "9/3", check=False).stderr
    assert "not running inside a job" in cli("update", "1/3", check=False).stderr


def test_secrets_do_not_reach_the_database(cli):
    secret = "hunter2-very-secret"
    cli("run", "--no-window", "--", sys.executable, "-c", "pass", "--password", secret)
    cli.wait_end()
    assert "***" in cli.job().command
    for path in cli.root.rglob("*"):
        assert not path.is_file() or secret.encode() not in path.read_bytes(), path


def test_modules_in_the_project_folder_do_not_shadow_ours(cli):
    (cli.cwd / "rich.py").write_text("raise SystemExit('shadowed')")
    entry = [sys.executable, "-P", "-m", "etarange", "run", "--no-notify", "--no-window", "--", sys.executable, "-c", "pass"]
    subprocess.run(entry, cwd=cli.cwd, env=cli.env, check=True, capture_output=True, timeout=30)
    assert cli.wait_end().status == DONE


def test_run_returns_while_the_job_keeps_going(cli):
    started = time.monotonic()
    cli("run", "--no-window", "--", sys.executable, "-c", "import time; time.sleep(6)")
    assert time.monotonic() - started < 5, "a caller capturing output must not wait for the job"
    assert cli.job().status == RUNNING
    assert cli.wait_end().status == DONE


@windows_only
def test_lost_processes_are_reported_as_error(cli):
    cli("run", "--no-window", "--", sys.executable, "-c", "import time; time.sleep(60)")
    job = cli.job()
    subprocess.run(["taskkill", "/F", "/PID", str(job.supervisor_pid)], check=True, capture_output=True)
    cli("list")
    assert cli.job().status == RUNNING, "the job itself is still alive"
    # No check: a venv's python.exe may exit by itself before taskkill reaches it.
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(job.child_pid)], capture_output=True)
    cli.wait(lambda: platform_.process_start_token(job.child_pid) is None)
    cli("list")
    assert cli.job().status == ERROR and "unexpectedly" in cli.job().note


def test_reused_pid_is_not_the_same_process():
    import os

    token = platform_.process_start_token(os.getpid())
    assert platform_.is_same_process(os.getpid(), token)
    assert not platform_.is_same_process(os.getpid(), "1")


SHELLS = {
    "cmd": ["cmd", "/k"],
    "powershell51": ["powershell", "-NoProfile", "-NoExit", "-Command"],
}


@windows_only
@pytest.mark.parametrize("shell", SHELLS)
def test_job_survives_when_its_terminal_is_killed(cli, shell):
    line = f'"{sys.executable}" -m etarange run --name survivor --no-notify --no-window -- "{sys.executable}" "{FAKE_AUDIO}" 10 0.5'
    if shell == "cmd":
        command = f'cmd /k "{line}"'
    else:
        command = subprocess.list2cmdline([*SHELLS[shell], "& " + line.replace('"', "'")])
    terminal = subprocess.Popen(command, cwd=cli.cwd, env=cli.env, creationflags=subprocess.CREATE_NEW_CONSOLE)
    try:
        cli.wait(lambda: cli.job() and cli.steps())
        assert terminal.poll() is None
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(terminal.pid)], capture_output=True)
    terminal.wait(10)
    done_at_close = cli.steps()[0].done
    assert cli.job().status == RUNNING and done_at_close < 10
    assert cli.wait_end().status == DONE
    assert cli.steps()[0].done == 10


def kill_on_close_job(allow_breakaway):
    """A job object like the ones some apps use to clean up everything they started."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    limits = ctypes.create_string_buffer(144)  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION on 64-bit
    limits[16:20] = (0x2000 | (0x800 if allow_breakaway else 0)).to_bytes(4, "little")
    handle = k32.CreateJobObjectW(None, None)
    assert k32.SetInformationJobObject(handle, 9, limits, len(limits))
    return k32, handle


@windows_only
@pytest.mark.parametrize("allow_breakaway", [True, False])
def test_session_that_kills_its_processes(cli, allow_breakaway):
    """Whether the job dies with its session must match what the user was told up front."""
    k32, handle = kill_on_close_job(allow_breakaway)
    session_code = (
        "import subprocess, sys, time\n"
        "sys.stdin.readline()\n"  # wait until we are inside the job object
        "r = subprocess.run(sys.argv[1:], capture_output=True, text=True)\n"
        "print(r.stderr.strip() or 'no warning', flush=True)\n"
        "time.sleep(60)"
    )
    run = [sys.executable, "-m", "etarange", "run", "--no-notify", "--no-window", "--", sys.executable, str(FAKE_AUDIO), "10", "0.4"]
    session = subprocess.Popen(
        [sys._base_executable, "-c", session_code, *run],
        cwd=cli.cwd, env=cli.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    with session:
        assert k32.AssignProcessToJobObject(handle, int(session._handle))
        session.stdin.write("\n")
        session.stdin.flush()
        message = session.stdout.readline()
        cli.wait(cli.steps)
        k32.CloseHandle(handle)
        session.wait(10)
    cli.wait(lambda: platform_.process_start_token(cli.job().child_pid) is None)
    cli("list")
    survived = cli.wait_end().status == DONE
    warned = "may be killed when the session closes" in message
    # Microsoft Store Python escapes even the strict session, so compare with what happened.
    # Where the tests themselves run in a session nothing may leave, the warning is always due.
    assert warned == (not survived or platform_.dies_with_session()), message
    if allow_breakaway:
        assert survived
