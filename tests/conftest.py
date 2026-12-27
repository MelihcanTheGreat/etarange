import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from etarange.store import Store

FAKE_AUDIO = Path(__file__).parents[1] / "examples" / "fake_audio.py"


class Cli:
    """Runs the real command line against a private data folder."""

    def __init__(self, root: Path, cwd: Path) -> None:
        self.root, self.cwd = root, cwd
        self.env = {k: v for k, v in os.environ.items() if k not in ("ETARANGE_JOB_ID", "PYTHONIOENCODING")}
        self.env["ETARANGE_DATA_DIR"] = str(root)

    def __call__(self, *args, check=True, timeout=30):
        if args[0] == "run" and "--notify" not in args:
            args = ("run", "--no-notify", *args[1:])
        args = [arg for arg in args if arg != "--notify"]
        result = subprocess.run(
            [sys.executable, "-m", "etarange", *map(str, args)],
            cwd=self.cwd, env=self.env, capture_output=True, encoding="utf-8", timeout=timeout,
        )
        if check:
            assert result.returncode == 0, result.stderr
        return result

    def job(self, job_id=1):
        store = Store(self.root)
        try:
            return store.job(job_id)
        finally:
            store.close()

    def steps(self, job_id=1):
        store = Store(self.root)
        try:
            return store.steps(job_id)
        finally:
            store.close()

    def wait(self, condition, timeout=20):
        deadline = time.monotonic() + timeout
        while not (value := condition()):
            assert time.monotonic() < deadline, f"timed out; jobs: {self('list').stdout}"
            time.sleep(0.05)
        return value

    def wait_end(self, job_id=1, timeout=20):
        return self.wait(lambda: (j := self.job(job_id)) and not j.active and j, timeout)


@pytest.fixture
def cli(tmp_path):
    cwd = tmp_path / "Ses Dosyaları ğüşİı"
    root = tmp_path / "Uygulama Verisi ç"
    cwd.mkdir()
    root.mkdir()
    return Cli(root, cwd)
